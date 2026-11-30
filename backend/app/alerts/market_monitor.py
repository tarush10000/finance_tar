"""Market-hours monitor: the job behind the 10-15 minute external cron.

Designed for a long-term investor, so it is deliberately quiet. It only speaks up when something is
notable and never repeats itself:

* Index (Nifty 50 / Sensex) falls by 1.5% / 3% / 5% in a day.
* Nifty falls 5% / 10% / 15% / 20% below its 52-week high (re-arms after a 3-point recovery).
* A held stock / ETF moves 3% / 5% / 8% in a day (gold ETFs use tighter 1.5% / 3% levels).

Mutual fund NAVs are published once a day, so funds cannot be watched intraday. When the market drops
the alert says how many of your equity funds are likely affected; the real NAV arrives in the nightly run.

De-duplication state lives in the `monitor_state` collection, so the job is safe to call as often as
you like, from several callers, or on a serverless host where every call is a fresh process.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.app.data_sources.yahoo_provider import YahooFinanceProvider
from backend.app.database.repositories import BotStateRepository, HoldingRepository, InstrumentRepository
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import Instrument, InstrumentType
from backend.app.utils.market_calendar import is_market_open, today_ist

logger = logging.getLogger(__name__)

INDICES: Tuple[Tuple[str, str], ...] = (("NIFTY 50", "^NSEI"), ("SENSEX", "^BSESN"))
INDEX_DAY_DROP_LEVELS: Tuple[float, ...] = (1.5, 3.0, 5.0)
DRAWDOWN_LEVELS: Tuple[float, ...] = (5.0, 10.0, 15.0, 20.0)
DRAWDOWN_REARM_BUFFER = 3.0
STOCK_DAY_LEVELS: Tuple[float, ...] = (3.0, 5.0, 8.0)
GOLD_DAY_LEVELS: Tuple[float, ...] = (1.5, 3.0)
NON_EQUITY_WORDS = ("liquid", "debt", "gilt", "overnight", "bond", "gold", "silver", "money market", "arbitrage")
BENCHMARK_FOR_DRAWDOWN = ("NIFTY 50", "^NSEI")


def is_gold_instrument(inst: Instrument) -> bool:
    text = f"{inst.symbol} {inst.company_name}".upper()
    return "GOLD" in text or "SGB" in inst.symbol.upper()


def is_equity_fund(inst: Instrument) -> bool:
    if inst.type != InstrumentType.MUTUAL_FUND:
        return False
    text = f"{inst.category or ''} {inst.company_name}".lower()
    return not any(w in text for w in NON_EQUITY_WORDS)


def highest_level_crossed(value: float, levels: Tuple[float, ...]) -> Optional[float]:
    """Highest level with value >= level (value is a positive magnitude)."""
    crossed = [lvl for lvl in levels if value >= lvl]
    return max(crossed) if crossed else None


class MonitorState:
    """Tiny de-duplication store."""

    def __init__(self, db: Any) -> None:
        self.col = db["monitor_state"]

    async def seen(self, key: str) -> bool:
        return await self.col.find_one({"_id": key}) is not None

    async def mark(self, key: str, **extra: Any) -> None:
        await self.col.update_one(
            {"_id": key}, {"$set": {"_id": key, "at": datetime.utcnow(), **extra}}, upsert=True
        )

    async def clear(self, key: str) -> None:
        await self.col.delete_one({"_id": key})

    async def get(self, key: str) -> Optional[Dict[str, Any]]:
        return await self.col.find_one({"_id": key})


class MarketMonitor:
    def __init__(
        self,
        db: Any,
        data_service: Optional[MarketDataService] = None,
        yahoo: Optional[YahooFinanceProvider] = None,
    ) -> None:
        self.db = db
        self.data = data_service or MarketDataService(db)
        self.yahoo = yahoo or YahooFinanceProvider()
        self.state = MonitorState(db)
        self.instruments = InstrumentRepository(db)
        self.holdings = HoldingRepository(db)

    # -- data hooks (overridden in tests) --------------------------------
    @staticmethod
    def _index_instrument(label: str, sym: str) -> Instrument:
        return Instrument(
            _id=f"index_{sym}", type=InstrumentType.STOCK, symbol=sym, company_name=label,
            provider_symbols={"yahoo": sym},
        )

    async def index_day_change(self, label: str, sym: str) -> Optional[float]:
        try:
            q = await self.yahoo.get_quote(self._index_instrument(label, sym))
        except Exception as exc:
            logger.info("Index quote failed for %s: %s", sym, exc)
            return None
        return q.change_pct

    async def index_drawdown_pct(self, label: str, sym: str, today: date) -> Optional[float]:
        """% below the 52-week high, with the high cached once per day."""
        key = f"hi52:{sym}"
        cached = await self.state.get(key)
        inst = self._index_instrument(label, sym)
        if not cached or cached.get("date") != today.isoformat():
            try:
                rows = await self.yahoo.get_historical(
                    inst, (today - timedelta(days=370)).isoformat(), today.isoformat()
                )
            except Exception as exc:
                logger.info("Index history failed for %s: %s", sym, exc)
                if not cached:
                    return None
            else:
                high = max(r.high for r in rows)
                await self.state.mark(key, date=today.isoformat(), high=high)
                cached = {"high": high}
        try:
            q = await self.yahoo.get_quote(inst)
        except Exception:
            return None
        high = float(cached["high"])
        if high <= 0:
            return None
        return max(0.0, (high - q.price) / high * 100.0)

    # -- evaluation ------------------------------------------------------
    async def _held_instruments(self) -> List[Instrument]:
        out: List[Instrument] = []
        for h in await self.holdings.list_all():
            if float(h.total_units) <= 0:
                continue
            inst = await self.instruments.get_by_id(h.instrument_id)
            if inst:
                out.append(inst)
        return out

    async def evaluate(self, today: Optional[date] = None) -> List[str]:
        """Return the (de-duplicated) alert messages that should be sent now."""
        today = today or today_ist()
        held = await self._held_instruments()
        equity_funds = [i for i in held if is_equity_fund(i)]
        messages: List[str] = []
        market_dropped = False

        # 1) index: big day drops
        for label, sym in INDICES:
            chg = await self.index_day_change(label, sym)
            if chg is None or chg >= 0:
                continue
            level = highest_level_crossed(-chg, INDEX_DAY_DROP_LEVELS)
            if level is None:
                continue
            key = f"day:{today}:{sym}:down:{level:g}"
            if await self.state.seen(key):
                continue
            await self.state.mark(key)
            market_dropped = True
            messages.append(f"🔻 *{label} is down {abs(chg):.1f}% today* (crossed -{level:g}%).")

        # 2) benchmark: distance below its 52-week high
        label, sym = BENCHMARK_FOR_DRAWDOWN
        dd = await self.index_drawdown_pct(label, sym, today)
        if dd is not None:
            fired_any = False
            for level in sorted(DRAWDOWN_LEVELS, reverse=True):
                key = f"dd:{sym}:{level:g}"
                if dd < level - DRAWDOWN_REARM_BUFFER:
                    await self.state.clear(key)  # recovered, re-arm
                elif dd >= level and not fired_any and not await self.state.seen(key):
                    # mark this and every lower level so we don't cascade 4 messages at once
                    for lower in DRAWDOWN_LEVELS:
                        if lower <= level:
                            await self.state.mark(f"dd:{sym}:{lower:g}")
                    fired_any = True
                    market_dropped = True
                    messages.append(
                        f"📉 *{label} is {dd:.1f}% below its 52-week high.*\n"
                        "_Long-term view: falls like this are normal; your SIPs keep buying at lower prices._"
                    )

        # 3) held stocks / ETFs (incl. gold ETFs)
        for inst in held:
            if inst.type != InstrumentType.STOCK:
                continue
            try:
                quote = await self.data.get_latest_quote(inst)
            except Exception:
                continue
            chg = quote.change_pct
            if chg is None or quote.price <= 0:
                continue
            levels = GOLD_DAY_LEVELS if is_gold_instrument(inst) else STOCK_DAY_LEVELS
            level = highest_level_crossed(abs(chg), levels)
            if level is None:
                continue
            direction = "up" if chg > 0 else "down"
            key = f"day:{today}:{inst.id}:{direction}:{level:g}"
            if await self.state.seen(key):
                continue
            await self.state.mark(key)
            icon = "🟢▲" if chg > 0 else "🔴▼"
            tag = " (gold)" if is_gold_instrument(inst) else ""
            messages.append(f"{icon} *{inst.symbol}*{tag} is {chg:+.1f}% today at ₹{quote.price:,.2f}.")

        if market_dropped and equity_funds:
            messages.append(
                f"ℹ️ You hold {len(equity_funds)} equity fund(s) that likely fell along with the market. "
                "Fund NAVs are published at night; I'll confirm in tonight's update."
            )
        return messages

    async def run(self, bot: Any, force: bool = False) -> Dict[str, Any]:
        """Evaluate and push messages to chats with notifications on. No-op outside market hours."""
        if not force and not is_market_open():
            return {"status": "skipped", "reason": "market closed"}
        messages = await self.evaluate()
        sent = 0
        if messages and bot is not None:
            text = "\n\n".join(messages)
            for chat in await BotStateRepository(self.db).list_all():
                if not chat.notifications_enabled:
                    continue
                try:
                    await bot.send_message(chat_id=chat.chat_id, text=text, parse_mode="Markdown")
                    sent += 1
                except Exception as exc:
                    logger.warning("Market alert delivery failed for %s: %s", chat.chat_id, exc)
        return {"status": "ok", "alerts": len(messages), "delivered_to": sent}
