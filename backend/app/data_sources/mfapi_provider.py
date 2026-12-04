"""MFapi.in adapter for Indian mutual fund NAV and scheme metadata."""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.app.data_sources.base import (
    MarketDataProvider,
    ProviderError,
    ProviderRateLimiter,
)
from backend.app.models.schemas import DataFreshness, FundNav, Instrument, MarketQuote
from backend.app.utils.market_calendar import IST

logger = logging.getLogger(__name__)


def parse_plan_and_option(scheme_name: str) -> Tuple[Optional[str], Optional[str]]:
    """Infer Direct/Regular and Growth/IDCW from scheme name."""
    lower = scheme_name.lower()
    plan = "Direct" if "direct" in lower else ("Regular" if "regular" in lower else None)
    if "growth" in lower:
        option = "Growth"
    elif "idcw" in lower or "dividend" in lower:
        option = "IDCW"
    else:
        option = None
    return plan, option


class MfapiProvider(MarketDataProvider):
    """Adapter for MFapi.in (https://www.mfapi.in/docs/). Free, no API key required."""

    name = "mfapi"
    BASE_URL = "https://api.mfapi.in"

    def __init__(self, rate_limiter: Optional[ProviderRateLimiter] = None) -> None:
        self.rate_limiter = rate_limiter or ProviderRateLimiter("mfapi", per_minute=120, per_day=20000)

    @staticmethod
    def _scheme_code(instrument: Instrument) -> str:
        code = instrument.scheme_code or instrument.provider_symbols.get("mfapi") or instrument.symbol
        return str(code).strip()

    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        code = self._scheme_code(instrument)
        await self.rate_limiter.acquire()

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{self.BASE_URL}/mf/{code}/latest")
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data") or []
        if not data:
            raise ProviderError(f"MFapi returned no latest NAV for scheme {code}")

        latest = data[0]
        nav = float(latest["nav"])
        nav_date = datetime.strptime(latest["date"], "%d-%m-%Y").replace(tzinfo=IST)
        return MarketQuote(
            instrument_id=instrument.id,
            symbol=code,
            price=nav,
            market_timestamp=nav_date,
            source=self.name,
            freshness=DataFreshness.LAST_CLOSE,
            note="Mutual fund NAV is published once daily, not intraday.",
        )

    async def get_historical(
        self, instrument: Instrument, start_date: str, end_date: str
    ) -> List[FundNav]:
        code = self._scheme_code(instrument)
        await self.rate_limiter.acquire()

        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.get(f"{self.BASE_URL}/mf/{code}")
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data") or []
        navs: List[FundNav] = []
        for row in data:
            try:
                iso_date = datetime.strptime(row["date"], "%d-%m-%Y").date().isoformat()
                nav_val = float(row["nav"])
            except (KeyError, ValueError):
                continue
            if nav_val <= 0:
                continue
            if start_date <= iso_date <= end_date:
                navs.append(
                    FundNav(
                        instrument_id=instrument.id,
                        date=iso_date,
                        nav=nav_val,
                        source=self.name,
                    )
                )
        navs.sort(key=lambda x: x.date)
        return navs

    async def get_scheme_latest(self, scheme_code: str) -> Dict[str, Any]:
        """Return {'meta': {...incl. isin_growth/isin_div_reinvestment}, 'nav': float|None}."""
        await self.rate_limiter.acquire()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{self.BASE_URL}/mf/{scheme_code}/latest")
            resp.raise_for_status()
            payload = resp.json()
        data = payload.get("data") or []
        return {"meta": payload.get("meta") or {}, "nav": float(data[0]["nav"]) if data else None}

    async def get_scheme_meta(self, scheme_code: str) -> Dict[str, Any]:
        return (await self.get_scheme_latest(scheme_code))["meta"]

    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []
        await self.rate_limiter.acquire()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{self.BASE_URL}/mf/search", params={"q": query})
            resp.raise_for_status()
            items = resp.json()

        results: List[Dict[str, Any]] = []
        for item in items[:25]:
            name = item.get("schemeName", "")
            plan, option = parse_plan_and_option(name)
            results.append(
                {
                    "scheme_code": str(item.get("schemeCode")),
                    "scheme_name": name,
                    "plan": plan,
                    "option": option,
                }
            )
        return results
