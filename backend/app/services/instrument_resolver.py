"""Resolve user input (symbol / name / scheme code) into registered Instruments."""

import logging
from typing import Any, List, Optional

from backend.app.data_sources.mfapi_provider import MfapiProvider
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider, to_yahoo_symbol
from backend.app.database.repositories import InstrumentRepository
from backend.app.models.schemas import Instrument, InstrumentType

logger = logging.getLogger(__name__)


class InstrumentResolver:
    """Finds instruments in the registry, or validates + registers them from Yahoo / MFapi."""

    def __init__(
        self,
        db: Any,
        yahoo: Optional[YahooFinanceProvider] = None,
        mfapi: Optional[MfapiProvider] = None,
    ) -> None:
        self.repo = InstrumentRepository(db)
        self.yahoo = yahoo or YahooFinanceProvider()
        self.mfapi = mfapi or MfapiProvider()

    # ---- stocks -------------------------------------------------------
    async def ensure_stock(self, symbol: str, exchange: str = "NSE") -> Optional[Instrument]:
        """Return the stock instrument, registering it after validating the ticker on Yahoo."""
        sym = symbol.strip().upper()
        if sym.endswith(".BO"):
            exchange, sym = "BSE", sym[:-3]
        elif sym.endswith(".NS"):
            exchange, sym = "NSE", sym[:-3]
        if not sym or " " in sym:
            return None
        inst_id = f"stock_{exchange.lower()}_{sym.lower()}"
        existing = await self.repo.get_by_id(inst_id)
        if existing:
            return existing
        info = await self.yahoo.lookup(sym, exchange)
        if not info:
            return None
        inst = Instrument(
            _id=inst_id,
            type=InstrumentType.STOCK,
            symbol=sym,
            exchange=exchange,
            company_name=info["name"],
            provider_symbols={"yahoo": to_yahoo_symbol(sym, exchange)},
        )
        await self.repo.upsert(inst)
        return inst

    async def search_stocks(self, query: str) -> List[dict]:
        return await self.yahoo.get_instruments(query)

    # ---- mutual funds -------------------------------------------------
    async def ensure_fund(self, scheme_code: str, name: Optional[str] = None) -> Optional[Instrument]:
        code = scheme_code.strip()
        if not code.isdigit():
            return None
        inst_id = f"mf_{code}"
        existing = await self.repo.get_by_id(inst_id)
        if existing:
            return existing
        meta: dict = {}
        try:
            meta = await self.mfapi.get_scheme_meta(code)
        except Exception as exc:
            logger.info("MFapi meta lookup failed for %s: %s", code, exc)
        if not meta and not name:
            return None  # scheme code does not exist
        from backend.app.data_sources.mfapi_provider import parse_plan_and_option

        scheme_name = meta.get("scheme_name") or name or f"Scheme {code}"
        plan, option = parse_plan_and_option(scheme_name)
        inst = Instrument(
            _id=inst_id,
            type=InstrumentType.MUTUAL_FUND,
            symbol=code,
            scheme_code=code,
            company_name=scheme_name,
            amc=meta.get("fund_house"),
            category=meta.get("scheme_category"),
            plan=plan,
            option=option,
            provider_symbols={"mfapi": code},
        )
        await self.repo.upsert(inst)
        return inst

    async def search_funds(self, query: str) -> List[dict]:
        try:
            return await self.mfapi.get_instruments(query)
        except Exception as exc:
            logger.info("MFapi search failed for %s: %s", query, exc)
            return []

    async def resolve_fund_by_name(self, query: str) -> Optional[Instrument]:
        """Best mutual fund for a free-text name; prefers the Direct + Growth variant of the closest name."""
        import difflib
        import re

        # MFapi does substring matching ("hdfc mid cap" misses "HDFC Mid-Cap ..."), so back off to
        # shorter queries and let the similarity ranking below pick the right one.
        words = query.split()
        results: list = []
        for n in range(len(words), 1 if len(words) > 1 else 0, -1):
            results = await self.search_funds(" ".join(words[:n]))
            if results:
                break
        if not results:
            return None
        strip = re.compile(r"\b(direct|regular|plan|growth|idcw|dividend|option|payout|reinvestment|monthly|annual|bonus)\b|[-()]", re.I)

        def base(s: str) -> str:
            return re.sub(r"\s+", " ", strip.sub(" ", s)).strip().lower()

        want = base(query)

        def rank(r: dict) -> tuple:
            return (
                r.get("plan") == "Direct" and r.get("option") == "Growth",
                r.get("option") == "Growth",
                difflib.SequenceMatcher(None, want, base(r["scheme_name"])).ratio(),
                -len(r["scheme_name"]),
            )

        best = max(results, key=rank)
        return await self.ensure_fund(best["scheme_code"], best["scheme_name"])

    # ---- generic ------------------------------------------------------
    async def resolve_any(self, query: str) -> Optional[Instrument]:
        """Registry first; then numeric => fund code, else a stock ticker, else a fund name."""
        q = query.strip()
        if not q:
            return None
        exact = await self.repo.get_by_id(f"stock_nse_{q.lower().replace('.ns', '')}")
        if exact:
            return exact
        matches = await self.repo.find_by_symbol_or_code(q)
        if matches:
            return matches[0]
        if q.isdigit():
            return await self.ensure_fund(q)
        stock = await self.ensure_stock(q)
        if stock:
            return stock
        return await self.resolve_fund_by_name(q)
