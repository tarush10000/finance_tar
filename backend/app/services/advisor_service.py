"""SIP advisor: gathers real inputs (SIPs, valuation, index falls, portfolio mix, fund ratings) and applies
the rules in analysis/sip_advisor.py. Nothing here moves money; it only produces suggestions."""

import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.app.alerts.market_monitor import NON_EQUITY_WORDS, is_gold_instrument
from backend.app.analysis.fund_scorecard import is_foreign_or_fof
from backend.app.analysis.sip_advisor import (
    advise_equity,
    advise_gold,
    advise_unadjusted,
    asset_mix,
    mix_note,
)
from backend.app.analysis.plan import (
    BUCKET_VALUATION_KEY,
    BUCKETS,
    VALUATION_KEY_BUCKET,
    clean_plan,
    debt_reason,
    equity_reason,
    gold_reason,
    plan_total,
    rebalance,
)
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider
from backend.app.database.repositories import BotStateRepository, InstrumentRepository
from backend.app.models.schemas import Instrument, InstrumentType, SipSchedule, SipStatus
from backend.app.services.portfolio_service import PortfolioService
from backend.app.services.scorecard_service import ScorecardService
from backend.app.services.valuation_service import ValuationService
from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)

# the ETF/index series used to measure "how far has this part of the market fallen"
PROXY = {
    "nifty50": "NIFTYBEES.NS", "next50": "JUNIORBEES.NS", "midcap150": "MOM100.NS",
    "smallcap250": "NIFTYSMLCAP250.NS", "nifty500": "NIFTYBEES.NS",
}
GOLD_PROXY = "GOLDBEES.NS"
DEBT_WORDS = tuple(w for w in NON_EQUITY_WORDS if w not in ("gold", "silver"))


def valuation_key_for(category: Optional[str], name: str) -> Optional[str]:
    """Which index's valuation says whether this equity fund's part of the market is cheap."""
    text = f"{category or ''} {name}".lower()
    if "next 50" in text:
        return "next50"
    if "small" in text:
        return "smallcap250"
    if "mid" in text and "large" not in text:
        return "midcap150"
    if "large cap" in text or "largecap" in text or "bluechip" in text or "nifty 50" in text or "nifty50" in text:
        return "nifty50"
    return "nifty500"  # flexi / multi / ELSS / focused / value / large & mid ...


def asset_class(inst: Instrument) -> str:
    """'gold', 'equity' or 'other' (debt, hybrid, overseas ...)."""
    if is_gold_instrument(inst):
        return "gold"
    if inst.type == InstrumentType.STOCK:
        return "equity"
    text = f"{inst.category or ''} {inst.company_name}".lower()
    if is_foreign_or_fof(inst.category, inst.company_name) or "hybrid" in text or any(w in text for w in DEBT_WORDS):
        return "other"
    return "equity"


MONTHLY_FACTOR = {"WEEKLY": 52 / 12, "QUARTERLY": 1 / 3}


def monthly_amount(sip: SipSchedule) -> float:
    """What a SIP puts in per month: weekly instalments add up (52/12 a month), quarterly ones spread out."""
    return float(sip.amount) * MONTHLY_FACTOR.get(sip.frequency.value, 1.0)


def next_sip_date(sip: SipSchedule, today: date) -> Optional[date]:
    if sip.next_instalment:
        try:
            d = date.fromisoformat(sip.next_instalment)
            if d >= today:
                return d
        except ValueError:
            pass
    day = min(max(int(sip.day_of_month or 1), 1), 28)
    this_month = date(today.year, today.month, day)
    if this_month >= today:
        return this_month
    return date(today.year + (today.month == 12), today.month % 12 + 1, day)


class AdvisorService:
    def __init__(self, db: Any, yahoo: Optional[YahooFinanceProvider] = None) -> None:
        self.db = db
        self.yahoo = yahoo or YahooFinanceProvider()
        self.valuation = ValuationService(db)
        self.portfolio = PortfolioService(db)
        self.instruments = InstrumentRepository(db)
        self._series: Dict[str, List[float]] = {}

    # -- market inputs ---------------------------------------------------
    async def _closes(self, symbol: str) -> List[float]:
        if symbol not in self._series:
            end = today_ist()
            try:
                rows = await self.yahoo.get_close_series(symbol, (end - timedelta(days=380)).isoformat(), end.isoformat())
            except Exception as exc:
                logger.info("Advisor: %s history unavailable: %s", symbol, exc)
                rows = []
            self._series[symbol] = [c for _, c in rows]
        return self._series[symbol]

    async def drawdown_pct(self, symbol: str) -> Optional[float]:
        closes = (await self._closes(symbol))[-252:]
        if len(closes) < 30:
            return None
        return max(0.0, (max(closes) - closes[-1]) / max(closes) * 100.0)

    async def range_position(self, symbol: str) -> Optional[float]:
        """Where the price sits in its 52-week range: 0 = at the low, 1 = at the high."""
        closes = (await self._closes(symbol))[-252:]
        if len(closes) < 30 or max(closes) == min(closes):
            return None
        return (closes[-1] - min(closes)) / (max(closes) - min(closes))

    async def below_200dma(self, symbol: str) -> Optional[bool]:
        closes = await self._closes(symbol)
        if len(closes) < 200:
            return None
        return closes[-1] < sum(closes[-200:]) / 200.0

    async def prepare_valuation(self) -> Dict[str, Dict[str, Any]]:
        """Make sure history exists (first run backfills ~130 monthly files in a few seconds) and is current."""
        snaps = await self.valuation.all_snapshots()
        today = today_ist().isoformat()
        stale = not snaps or min(s["as_of"] for s in snaps.values()) < (today_ist() - timedelta(days=5)).isoformat()
        thin = not snaps or min(s["samples"] for s in snaps.values()) < 36
        if thin or stale:
            try:
                if thin:
                    await self.valuation.ensure_history(budget_seconds=25)
                await self.valuation.update_latest()
            except Exception as exc:  # never fail the advisor over a data hiccup
                logger.info("Valuation refresh failed: %s", exc)
            snaps = await self.valuation.all_snapshots()
        return snaps

    # -- portfolio mix ---------------------------------------------------
    async def portfolio_mix(self) -> Tuple[Dict[str, float], Dict[str, float]]:
        """(₹ by class, % by class) of everything you hold today."""
        summary = await self.portfolio.get_portfolio_summary()
        values = {"equity": 0.0, "gold": 0.0, "other": 0.0}
        for h in summary["holdings"]:
            inst = await self.instruments.get_by_id(h["instrument_id"])
            if inst:
                values[asset_class(inst)] += h["current_value"]
        return values, asset_mix(values)

    # -- the advice ------------------------------------------------------
    async def advise(self, chat_id: int) -> Dict[str, Any]:
        settings = await BotStateRepository(self.db).get_or_create(chat_id)
        flex = max(0, settings.sip_flex_pct) / 100.0
        snaps = await self.prepare_valuation()
        values, weights = await self.portfolio_mix()
        scorer = ScorecardService(self.db)
        items: List[Dict[str, Any]] = []

        for sip in await self.portfolio.sips.list_all():
            if sip.status == SipStatus.CANCELLED:
                continue
            inst = await self.instruments.get_by_id(sip.instrument_id)
            if not inst:
                continue
            current = float(sip.amount)
            if sip.base_amount is None:  # first time we see it, today's amount becomes your "normal"
                sip.base_amount = sip.amount
                await self.portfolio.sips.upsert(sip)
            base = float(sip.base_amount)
            cls = asset_class(inst)
            card = await scorer.cached(inst.id)
            quality = card.get("verdict") if card else None
            valuation = None

            if sip.status == SipStatus.PAUSED:
                advice = advise_unadjusted("this SIP is paused", current)
            elif flex == 0:
                advice = advise_unadjusted("suggestions are switched off in settings", current)
            elif cls == "gold":
                advice = advise_gold(base, current, weights["gold"], settings.gold_target_pct,
                                     await self.below_200dma(GOLD_PROXY), flex, await self.range_position(GOLD_PROXY))
            elif cls == "equity":
                key = valuation_key_for(inst.category, inst.company_name)
                valuation = snaps.get(key)
                advice = advise_equity(base, current, valuation, await self.drawdown_pct(PROXY[key]), flex, quality)
            else:
                advice = advise_unadjusted("debt, hybrid and overseas funds manage their own mix, so I leave the amount alone", current)

            items.append({
                "sip_id": sip.sip_id, "instrument_id": inst.id, "name": inst.company_name, "class": cls,
                "base": base, "current": current, "status": sip.status.value, "quality": quality,
                "quality_known": card is not None, "valuation_label": valuation["label"] if valuation else None,
                "next_date": (next_sip_date(sip, today_ist()) or today_ist()).isoformat(), **advice,
            })

        return {
            "flex_pct": settings.sip_flex_pct, "gold_target": settings.gold_target_pct,
            "weights": weights, "values": values, "valuation": snaps,
            "mix_note": mix_note(weights, settings.gold_target_pct) if sum(values.values()) > 0 else None,
            "sips": items,
        }

    # -- the monthly plan ------------------------------------------------
    async def sips_by_bucket(self) -> Dict[str, float]:
        """₹ per month you currently run as active SIPs, grouped into plan buckets."""
        out: Dict[str, float] = {k: 0.0 for k in BUCKETS}
        for sip in await self.portfolio.sips.list_all():
            if sip.status != SipStatus.ACTIVE:
                continue
            inst = await self.instruments.get_by_id(sip.instrument_id)
            if not inst:
                continue
            cls = asset_class(inst)
            if cls == "gold":
                bucket = "gold"
            elif cls == "other":
                bucket = "debt"
            else:
                bucket = VALUATION_KEY_BUCKET[valuation_key_for(inst.category, inst.company_name)]
            out[bucket] += monthly_amount(sip)
        return out

    async def advise_plan(self, chat_id: int) -> Dict[str, Any]:
        """This month's split of your fixed monthly plan. `plan` is None if the user hasn't set one up yet."""
        settings = await BotStateRepository(self.db).get_or_create(chat_id)
        if not settings.plan:
            return {"plan": None}
        plan = clean_plan(settings.plan)
        total = plan_total(plan)
        flex = max(0, settings.sip_flex_pct) / 100.0
        snaps = await self.prepare_valuation()
        values, weights = await self.portfolio_mix()
        has_holdings = sum(values.values()) > 0

        advice: Dict[str, Dict[str, Any]] = {}
        desired: Dict[str, float] = {}
        for key, base in plan.items():
            if base <= 0 or key == "debt":
                continue
            if flex == 0:
                adv = advise_unadjusted("suggestions are switched off in settings", base)
            elif key == "gold":
                if not has_holdings:
                    adv = advise_unadjusted("add your holdings (or /zsync) so I can compare gold with your target", base)
                else:
                    target = plan["gold"] / total * 100.0 if total else settings.gold_target_pct
                    adv = advise_gold(base, base, weights["gold"], target, await self.below_200dma(GOLD_PROXY), flex,
                                      await self.range_position(GOLD_PROXY))
            else:
                vkey = BUCKET_VALUATION_KEY[key]
                adv = advise_equity(base, base, snaps.get(vkey), await self.drawdown_pct(PROXY[vkey]), flex)
            advice[key] = adv
            desired[key] = adv["suggested"]

        final = rebalance(plan, desired, flex)
        mine = await self.sips_by_bucket()
        gold_range = await self.range_position(GOLD_PROXY) if plan.get("gold", 0) > 0 and flex else None
        buckets = []
        for key, label in BUCKETS.items():
            if plan[key] <= 0:
                continue
            adv = advice.get(key)
            diff = final[key] - plan[key]
            tilts_on = flex > 0
            if key == "debt":
                why = debt_reason(diff, total)
            elif key == "gold":
                overweight = has_holdings and weights["gold"] > plan["gold"] / total * 100.0 + 3
                why = gold_reason(gold_range, overweight, diff, tilts_on)
            else:
                near_high = bool(adv) and any(sig["name"] == "At its high" for sig in adv["signals"])
                why = equity_reason(snaps.get(BUCKET_VALUATION_KEY[key]), near_high, tilts_on)
            buckets.append({
                "key": key, "label": label, "plan": plan[key], "suggested": final[key],
                "wanted": desired.get(key), "signals": adv["signals"] if adv else [], "why": why,
                "running": mine.get(key, 0.0),
                "valuation_label": (snaps.get(BUCKET_VALUATION_KEY.get(key, "")) or {}).get("label"),
            })
        return {"plan": plan, "total": total, "flex_pct": settings.sip_flex_pct, "buckets": buckets,
                "valuation": snaps, "weights": weights, "has_holdings": has_holdings,
                "running_total": sum(mine.values())}

    # -- monthly review --------------------------------------------------
    async def due_for_review(self, today: Optional[date] = None, window_days: int = 4) -> List[SipSchedule]:
        """Active SIPs whose next instalment is 1-4 days away and that we haven't reviewed for that date."""
        today = today or today_ist()
        due = []
        for sip in await self.portfolio.sips.list_all():
            if sip.status != SipStatus.ACTIVE:
                continue
            nxt = next_sip_date(sip, today)
            if nxt and 1 <= (nxt - today).days <= window_days:
                if not await self.db["monitor_state"].find_one({"_id": f"sip_review:{sip.sip_id}:{nxt.isoformat()}"}):
                    due.append(sip)
        return due

    async def mark_reviewed(self, sip: SipSchedule, today: Optional[date] = None) -> None:
        nxt = next_sip_date(sip, today or today_ist())
        key = f"sip_review:{sip.sip_id}:{nxt.isoformat()}"
        await self.db["monitor_state"].update_one(
            {"_id": key}, {"$set": {"_id": key, "at": datetime.utcnow()}}, upsert=True
        )

    async def warm_scorecards(self, max_funds: int = 2) -> int:
        """Rate a couple of held equity funds that have no recent scorecard, so the advisor can show their rating
        without making you wait. Called by the nightly job."""
        scorer, done = ScorecardService(self.db), 0
        for sip in await self.portfolio.sips.list_all():
            inst = await self.instruments.get_by_id(sip.instrument_id)
            if done >= max_funds or not inst or inst.type != InstrumentType.MUTUAL_FUND or asset_class(inst) != "equity":
                continue
            if await scorer.cached(inst.id, max_age_days=10) is None:
                try:
                    await scorer.scorecard(inst)
                    done += 1
                except Exception as exc:
                    logger.info("Scorecard warm-up failed for %s: %s", inst.id, exc)
        return done

    async def set_base_to_current(self, sip_id: str) -> Optional[SipSchedule]:
        sip = await self.portfolio.sips.get_by_id(sip_id)
        if sip:
            sip.base_amount = sip.amount
            await self.portfolio.sips.upsert(sip)
        return sip
