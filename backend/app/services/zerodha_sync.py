"""Import Zerodha demat holdings (stocks + ETFs) and mutual fund holdings into the ledger."""

import difflib
import asyncio
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from backend.app.data_sources.zerodha_client import ZerodhaClient
from backend.app.database.repositories import HoldingRepository, WatchlistRepository
from backend.app.models.schemas import (
    Instrument,
    SipFrequency,
    SipSchedule,
    SipStatus,
    TransactionType,
    WatchlistItem,
)
from backend.app.services.instrument_resolver import InstrumentResolver
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)

SESSION_ID = "zerodha"


class ZerodhaSessionRepository:
    """Stores the daily Kite access token (valid until ~6 AM IST next day)."""

    def __init__(self, db: Any) -> None:
        self.col = db["broker_sessions"]

    async def save(self, access_token: str, user_name: str = "") -> None:
        await self.col.update_one(
            {"_id": SESSION_ID},
            {"$set": {"_id": SESSION_ID, "access_token": access_token, "user_name": user_name,
                      "saved_at": datetime.utcnow()}},
            upsert=True,
        )

    async def get(self) -> Optional[Dict[str, Any]]:
        return await self.col.find_one({"_id": SESSION_ID})


def _stock_symbol_candidates(tradingsymbol: str) -> List[str]:
    ts = tradingsymbol.strip().upper()
    out = [ts]
    if "-" in ts and ts.split("-")[-1] in ("BE", "E", "BZ", "SM", "ST", "N1"):
        out.append(ts.rsplit("-", 1)[0])
    return out


class ZerodhaSync:
    def __init__(self, db: Any, client: ZerodhaClient, resolver: Optional[InstrumentResolver] = None) -> None:
        self.db = db
        self.client = client
        self.resolver = resolver or InstrumentResolver(db)
        self.portfolio = PortfolioService(db)
        self.holdings = HoldingRepository(db)
        self._held_by_name: Dict[str, Instrument] = {}

    async def _reconcile(self, inst: Instrument, qty: Decimal, avg: Decimal, last: Decimal) -> Optional[str]:
        """Bring the ledger position to Zerodha's quantity/average cost via an adjusting transaction."""
        cur = await self.holdings.get_by_instrument(inst.id)
        cur_units = Decimal(cur.total_units) if cur else Decimal("0")
        cur_cost = Decimal(cur.total_invested) if cur else Decimal("0")
        delta = qty - cur_units
        if abs(delta) < Decimal("0.0001"):
            return None
        today = today_ist().isoformat()
        if delta > 0:
            # price the adjustment so the combined average cost equals Zerodha's average
            price = (qty * avg - cur_cost) / delta
            if price <= 0 or (avg > 0 and not (avg / 5 <= price <= avg * 5)):
                price = avg  # ledger cost was inconsistent; don't let rounding blow up the price
            await self.portfolio.record_transaction(
                inst.id, TransactionType.BUY, today, delta, price.quantize(Decimal("0.0001")),
                notes="Zerodha sync adjustment", source="zerodha_sync",
            )
            return f"+{delta:g}"
        await self.portfolio.record_transaction(
            inst.id, TransactionType.SELL, today, -delta, last if last > 0 else avg,
            notes="Zerodha sync adjustment", source="zerodha_sync",
        )
        return f"{delta:g}"

    async def sync(self) -> Dict[str, Any]:
        synced_ids: set = set()
        report: Dict[str, Any] = {"removed": [], "equity": [], "etf_or_equity_count": 0, "mf": [], "unmatched": [], "unchanged": 0}

        for h in await self.client.holdings():
            qty = Decimal(str(h.get("quantity", 0))) + Decimal(str(h.get("t1_quantity", 0)))
            if qty <= 0:
                continue
            symbol, exch = h["tradingsymbol"], h.get("exchange", "NSE")
            inst = None
            for cand in _stock_symbol_candidates(symbol):
                inst = await self.resolver.ensure_stock(cand, exch if exch in ("NSE", "BSE") else "NSE")
                if inst:
                    break
            if not inst:
                report["unmatched"].append(f"{symbol} (not found on Yahoo)")
                continue
            synced_ids.add(inst.id)
            change = await self._reconcile(
                inst, qty, Decimal(str(h.get("average_price", 0))), Decimal(str(h.get("last_price", 0)))
            )
            report["etf_or_equity_count"] += 1
            if change:
                report["equity"].append(f"{inst.symbol} {change}")
            else:
                report["unchanged"] += 1

        try:
            mf_rows = await self.client.mf_holdings()
        except Exception as exc:  # MF endpoint is optional for some accounts
            logger.info("Zerodha MF holdings unavailable: %s", exc)
            mf_rows = []
            report["unmatched"].append(f"Mutual funds skipped: {exc}")
        mf_rows = [h for h in mf_rows if Decimal(str(h.get("quantity", 0))) > 0]
        # match all funds at once (each match is several MFapi requests), not one after another
        matched = await asyncio.gather(*[self._match_fund(h) for h in mf_rows], return_exceptions=True)
        for h, inst in zip(mf_rows, matched):
            qty = Decimal(str(h.get("quantity", 0)))
            if isinstance(inst, Exception):
                logger.info("Fund match failed for %s: %s", h.get("fund"), inst)
                inst = None
            if not inst:
                report["unmatched"].append(f"MF: {h.get('fund', h.get('tradingsymbol'))}")
                continue
            self._held_by_name[str(h.get("fund", "")).strip().lower()] = inst
            synced_ids.add(inst.id)
            change = await self._reconcile(
                inst, qty, Decimal(str(h.get("average_price", 0))), Decimal(str(h.get("last_price", 0)))
            )
            if change:
                report["mf"].append(f"{inst.company_name[:30]} {change}")
            else:
                report["unchanged"] += 1
        await self._sync_sips(synced_ids, report)
        await self._remove_stale(synced_ids, report)
        report["watching"] = await self._auto_watch(synced_ids)
        return report

    async def _sync_sips(self, synced_ids: set, report: Dict[str, Any]) -> None:
        """Import the SIPs set up on Coin so amounts and next dates are tracked automatically."""
        report.setdefault("sips", [])
        try:
            rows = await self.client.mf_sips()
        except Exception as exc:  # optional extra: never let it undo a holdings sync that already worked
            logger.info("Zerodha SIPs unavailable: %s", exc)
            report["unmatched"].append(f"SIPs skipped: {exc}")
            return
        for row in rows:
            kite_id = str(row.get("sip_id") or "").strip()
            if not kite_id:
                continue
            # A SIP row has no NAV to tell Growth from IDCW, so prefer the instrument already matched for the
            # same fund name in your holdings; otherwise fall back to ISIN matching.
            inst = self._held_by_name.get(str(row.get("fund", "")).strip().lower()) or await self._match_fund(
                {"fund": row.get("fund", ""), "tradingsymbol": row.get("tradingsymbol", "")}
            )
            if not inst:
                report["unmatched"].append(f"SIP: {row.get('fund') or kite_id}")
                continue
            synced_ids.add(inst.id)
            status = {"ACTIVE": SipStatus.ACTIVE, "PAUSED": SipStatus.PAUSED}.get(
                str(row.get("status", "")).upper(), SipStatus.CANCELLED
            )
            freq = {"WEEKLY": SipFrequency.WEEKLY, "QUARTERLY": SipFrequency.QUARTERLY}.get(
                str(row.get("frequency", "")).upper(), SipFrequency.MONTHLY
            )
            amount = str(Decimal(str(row.get("instalment_amount") or 0)).normalize())
            created = str(row.get("created") or "")[:10] or today_ist().isoformat()
            sip_id = f"zsip_{kite_id}"
            existing = await self.portfolio.sips.get_by_id(sip_id)
            sip = existing or SipSchedule(
                sip_id=sip_id, instrument_id=inst.id, scheme_name=inst.company_name,
                amount=amount, start_date=created, source="zerodha",
            )
            changed = existing is None or (existing.amount, existing.status) != (amount, status)
            sip.instrument_id, sip.scheme_name = inst.id, inst.company_name
            sip.amount, sip.status, sip.frequency = amount, status, freq
            sip.day_of_month = int(row.get("instalment_day") or sip.day_of_month or 1)
            sip.completed_instalments = row.get("completed_instalments")
            sip.next_instalment = (str(row.get("next_instalment") or "")[:10] or None)
            await self.portfolio.sips.upsert(sip)
            if changed:
                report["sips"].append(f"{inst.company_name[:28]} ₹{Decimal(amount):,.0f} ({status.value.lower()})")

    async def _auto_watch(self, synced_ids: set) -> int:
        """Put every synced holding under watch (without touching entries you edited yourself)."""
        watch = WatchlistRepository(self.db)
        added = 0
        for inst_id in synced_ids:
            if await watch.add_if_missing(WatchlistItem(instrument_id=inst_id, notes="zerodha")):
                added += 1
        return added

    async def _remove_stale(self, synced_ids: set, report: Dict[str, Any]) -> None:
        """Undo positions created purely by earlier syncs that Zerodha no longer reports.

        (e.g. a fund that was matched to the wrong scheme variant in an earlier sync.) Manually
        entered transactions are never touched; reversals keep the audit trail.
        """
        for h in await self.holdings.list_all():
            if h.instrument_id in synced_ids or Decimal(h.total_units) <= 0:
                continue
            txs = await self.portfolio.transactions.list_by_instrument(h.instrument_id)
            active = [t for t in txs if t.transaction_type != TransactionType.REVERSAL]
            if active and all(t.source == "zerodha_sync" for t in active):
                reversed_ids = {t.reversal_of_tx_id for t in txs if t.reversal_of_tx_id}
                for t in active:
                    if t.tx_id not in reversed_ids:
                        await self.portfolio.reverse_transaction(t.tx_id, notes="Zerodha sync: no longer held / mismatched")
                report["removed"].append(h.name[:35])

    async def _match_fund(self, h: Dict[str, Any]) -> Optional[Instrument]:
        """Map a Zerodha MF holding to the exact MFapi scheme.

        Zerodha's `tradingsymbol` is the fund ISIN, so match on that (this tells Growth from IDCW
        variants, which have near-identical names but very different NAVs). Fall back to the name
        match whose NAV is closest to Zerodha's last price.
        """
        fund_name = h.get("fund", "")
        isin = (h.get("tradingsymbol") or "").strip().upper()
        last = float(h.get("last_price") or 0)
        if not fund_name:
            return None
        # remembered from an earlier sync: no searching needed (this is what keeps repeat syncs fast)
        map_key = isin or f"name:{fund_name.strip().lower()}"  # SIP rows may come without an ISIN
        known = await self.db["zerodha_fund_map"].find_one({"_id": map_key})
        if known:
            inst = await self.resolver.ensure_fund(known["scheme_code"], known.get("scheme_name"))
            if inst:
                return inst
        inst = await self._search_fund(fund_name, isin, last)
        if inst:
            await self.db["zerodha_fund_map"].update_one(
                {"_id": map_key}, {"$set": {"_id": map_key, "scheme_code": inst.id.replace("mf_", ""), "scheme_name": inst.company_name}},
                upsert=True)
        return inst

    async def _search_fund(self, fund_name: str, isin: str, last: float) -> Optional[Instrument]:
        results = await self.resolver.search_funds(fund_name)
        if not results:
            return None
        want = fund_name.lower()

        def name_score(r: Dict[str, Any]) -> float:
            return difflib.SequenceMatcher(None, want, r["scheme_name"].lower()).ratio()

        candidates = [r for r in sorted(results, key=name_score, reverse=True)[:8] if name_score(r) >= 0.6]
        best, best_gap = None, None

        async def latest(r: Dict[str, Any]) -> Any:
            try:
                return await self.resolver.mfapi.get_scheme_latest(r["scheme_code"])
            except Exception:
                return None

        infos = await asyncio.gather(*[latest(r) for r in candidates])  # the candidates are independent: ask together
        for r, info in zip(candidates, infos):
            if not info:
                continue
            meta, nav = info["meta"], info["nav"]
            if isin and isin in (meta.get("isin_growth"), meta.get("isin_div_reinvestment")):
                return await self.resolver.ensure_fund(r["scheme_code"], r["scheme_name"])
            if nav and last > 0:
                gap = abs(nav - last) / last
                if gap <= 0.05 and (best_gap is None or gap < best_gap):
                    best, best_gap = r, gap
        if best:
            return await self.resolver.ensure_fund(best["scheme_code"], best["scheme_name"])
        return None
