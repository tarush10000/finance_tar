"""Import Zerodha demat holdings (stocks + ETFs) and mutual fund holdings into the ledger."""

import difflib
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from backend.app.data_sources.zerodha_client import ZerodhaClient
from backend.app.database.repositories import HoldingRepository
from backend.app.models.schemas import Instrument, TransactionType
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
            if price <= 0:
                price = avg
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
        report: Dict[str, Any] = {"equity": [], "etf_or_equity_count": 0, "mf": [], "unmatched": [], "unchanged": 0}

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
        for h in mf_rows:
            qty = Decimal(str(h.get("quantity", 0)))
            if qty <= 0:
                continue
            inst = await self._match_fund(h.get("fund", ""))
            if not inst:
                report["unmatched"].append(f"MF: {h.get('fund', h.get('tradingsymbol'))}")
                continue
            change = await self._reconcile(
                inst, qty, Decimal(str(h.get("average_price", 0))), Decimal(str(h.get("last_price", 0)))
            )
            if change:
                report["mf"].append(f"{inst.company_name[:30]} {change}")
            else:
                report["unchanged"] += 1
        return report

    async def _match_fund(self, fund_name: str) -> Optional[Instrument]:
        """Map a Zerodha fund name to an MFapi scheme (best name match, Direct/Growth aware)."""
        if not fund_name:
            return None
        results = await self.resolver.search_funds(fund_name)
        if not results:
            return None
        want = fund_name.lower()

        def score(r: Dict[str, Any]) -> float:
            name = r["scheme_name"].lower()
            s = difflib.SequenceMatcher(None, want, name).ratio()
            for kw in ("direct", "regular", "growth", "idcw"):
                if (kw in want) == (kw in name):
                    s += 0.05
            return s

        best = max(results, key=score)
        if difflib.SequenceMatcher(None, want, best["scheme_name"].lower()).ratio() < 0.6:
            return None
        return await self.resolver.ensure_fund(best["scheme_code"], best["scheme_name"])
