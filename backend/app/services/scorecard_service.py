"""Gathers everything a fund scorecard needs (NAV history, benchmark, expense ratio, your holding)."""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from backend.app.analysis.fund_scorecard import DIVIDEND_YIELD_PCT, benchmark_for, build_scorecard
from backend.app.data_sources.amfi_ter import AmfiTerProvider
from backend.app.data_sources.mfapi_provider import MfapiProvider
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider
from backend.app.database.repositories import HoldingRepository
from backend.app.models.schemas import Instrument, InstrumentType
from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)


class ScorecardService:
    def __init__(
        self,
        db: Any,
        mfapi: Optional[MfapiProvider] = None,
        yahoo: Optional[YahooFinanceProvider] = None,
        ter: Optional[AmfiTerProvider] = None,
    ) -> None:
        self.db = db
        self.mfapi = mfapi or MfapiProvider()
        self.yahoo = yahoo or YahooFinanceProvider()
        self.ter = ter or AmfiTerProvider(db)

    async def _benchmark(self, inst: Instrument, start: str, end: str):
        pick = benchmark_for(inst.category, inst.company_name)
        if not pick:
            return None
        symbol, label = pick
        try:
            rows = await self.yahoo.get_close_series(symbol, start, end)
        except Exception as exc:
            logger.info("Benchmark %s unavailable: %s", symbol, exc)
            return None
        if len(rows) < 30:
            return None
        return label, [d for d, _ in rows], [c for _, c in rows]

    async def _holding_value(self, inst: Instrument, nav: float) -> Optional[float]:
        h = await HoldingRepository(self.db).get_by_instrument(inst.id)
        return float(h.total_units) * nav if h and float(h.total_units) > 0 else None

    async def cached(self, instrument_id: str, max_age_days: int = 14) -> Optional[Dict[str, Any]]:
        """A recently built scorecard, if any (used by the advisor so it never waits on the network)."""
        doc = await self.db["scorecard_cache"].find_one({"_id": instrument_id})
        if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(days=max_age_days):
            return doc.get("card")
        return None

    async def scorecard(self, inst: Instrument) -> Dict[str, Any]:
        card = await self._build(inst)
        if card.get("verdict") and card.get("instrument_id"):
            await self.db["scorecard_cache"].update_one(
                {"_id": inst.id}, {"$set": {"_id": inst.id, "at": datetime.utcnow(), "card": card}}, upsert=True
            )
        return card

    async def _build(self, inst: Instrument) -> Dict[str, Any]:
        if inst.type != InstrumentType.MUTUAL_FUND:
            raise ValueError("Scorecards are for mutual funds")
        end = today_ist().isoformat()
        navs = await self.mfapi.get_historical(inst, "2000-01-01", end)  # full history in one call
        if not navs:
            return build_scorecard(inst.company_name, inst.category, inst.plan, [], [])
        bench_start = max(navs[0].date, "2008-01-01")
        bench, ter = await asyncio.gather(
            self._benchmark(inst, bench_start, end),
            self.ter.lookup(inst.amc, inst.company_name),
        )
        value = await self._holding_value(inst, navs[-1].nav)
        pick = benchmark_for(inst.category, inst.company_name)
        card = build_scorecard(
            inst.company_name, inst.category, inst.plan,
            [n.date for n in navs], [n.nav for n in navs],
            bench=bench, ter=ter, holding_value=value,
            bench_yield_pct=DIVIDEND_YIELD_PCT.get(pick[0], 0.0) if pick else 0.0,
        )
        card["instrument_id"] = inst.id
        card["ter_as_of"] = ter.get("date") if ter else None
        return card
