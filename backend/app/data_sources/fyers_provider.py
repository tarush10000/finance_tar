"""FYERS API v3 adapter for Indian equities."""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx

from backend.app.config import get_settings
from backend.app.data_sources.base import (
    MarketDataProvider,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimiter,
)
from backend.app.models.schemas import DailyPrice, DataFreshness, Instrument, MarketQuote
from backend.app.utils.market_calendar import IST, is_market_open

logger = logging.getLogger(__name__)


class FyersProvider(MarketDataProvider):
    """Adapter for FYERS Standard API v3 (https://myapi.fyers.in/docsv3)."""

    name = "fyers"
    DATA_BASE_URL = "https://api-t1.fyers.in/data"

    def __init__(self, rate_limiter: Optional[ProviderRateLimiter] = None) -> None:
        self.rate_limiter = rate_limiter or ProviderRateLimiter("fyers", per_minute=60, per_day=10000)

    def _auth_headers(self) -> Dict[str, str]:
        settings = get_settings()
        if not settings.is_fyers_configured:
            raise ProviderNotConfiguredError(
                "FYERS API credentials (FYERS_APP_ID / FYERS_ACCESS_TOKEN) are not configured in .env"
            )
        return {"Authorization": f"{settings.fyers_app_id}:{settings.fyers_access_token}"}

    @staticmethod
    def resolve_symbol(instrument: Instrument) -> str:
        if "fyers" in instrument.provider_symbols:
            return instrument.provider_symbols["fyers"]
        exchange = (instrument.exchange or "NSE").upper()
        return f"{exchange}:{instrument.symbol.upper()}-EQ"

    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        headers = self._auth_headers()
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self.DATA_BASE_URL}/quotes",
                params={"symbols": symbol},
                headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()

        if payload.get("s") != "ok" or not payload.get("d"):
            raise ProviderError(f"FYERS quote error for {symbol}: {payload}")

        v = payload["d"][0].get("v", {})
        ltp = float(v.get("lp") or 0)
        prev_close = float(v.get("prev_close_price") or 0) or None
        change = float(v.get("ch") or 0) if v.get("ch") is not None else None
        change_pct = float(v.get("chp") or 0) if v.get("chp") is not None else None
        freshness = DataFreshness.LIVE if is_market_open() else DataFreshness.LAST_CLOSE

        return MarketQuote(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            price=ltp,
            prev_close=prev_close,
            change=change,
            change_pct=change_pct,
            open=float(v.get("open_price") or 0) or None,
            high=float(v.get("high_price") or 0) or None,
            low=float(v.get("low_price") or 0) or None,
            volume=int(v.get("volume") or 0),
            market_timestamp=datetime.now(IST),
            source=self.name,
            freshness=freshness,
        )

    async def get_quotes_batch(self, instruments: List[Instrument]) -> Dict[str, MarketQuote]:
        """Batch quote fetch for multiple stocks (up to 50 symbols per FYERS call)."""
        if not instruments:
            return {}
        headers = self._auth_headers()
        symbol_map = {self.resolve_symbol(inst): inst for inst in instruments}
        results: Dict[str, MarketQuote] = {}

        symbols_list = list(symbol_map.keys())
        for i in range(0, len(symbols_list), 50):
            chunk = symbols_list[i : i + 50]
            await self.rate_limiter.acquire()
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    f"{self.DATA_BASE_URL}/quotes",
                    params={"symbols": ",".join(chunk)},
                    headers=headers,
                )
                resp.raise_for_status()
                payload = resp.json()
            if payload.get("s") != "ok":
                continue
            freshness = DataFreshness.LIVE if is_market_open() else DataFreshness.LAST_CLOSE
            for item in payload.get("d", []):
                sym = item.get("n")
                inst = symbol_map.get(sym)
                if not inst:
                    continue
                v = item.get("v", {})
                ltp = float(v.get("lp") or 0)
                if ltp <= 0:
                    continue
                results[inst.id] = MarketQuote(
                    instrument_id=inst.id,
                    symbol=inst.symbol,
                    price=ltp,
                    prev_close=float(v.get("prev_close_price") or 0) or None,
                    change=float(v.get("ch") or 0) if v.get("ch") is not None else None,
                    change_pct=float(v.get("chp") or 0) if v.get("chp") is not None else None,
                    open=float(v.get("open_price") or 0) or None,
                    high=float(v.get("high_price") or 0) or None,
                    low=float(v.get("low_price") or 0) or None,
                    volume=int(v.get("volume") or 0),
                    market_timestamp=datetime.now(IST),
                    source=self.name,
                    freshness=freshness,
                )
        return results

    async def get_historical(
        self, instrument: Instrument, start_date: str, end_date: str
    ) -> List[DailyPrice]:
        headers = self._auth_headers()
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()

        params = {
            "symbol": symbol,
            "resolution": "D",
            "date_format": "1",
            "range_from": start_date,
            "range_to": end_date,
            "cont_flag": "1",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                f"{self.DATA_BASE_URL}/history",
                params=params,
                headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()

        if payload.get("s") not in ("ok", "no_data"):
            raise ProviderError(f"FYERS history error for {symbol}: {payload}")

        candles = payload.get("candles") or []
        prices: List[DailyPrice] = []
        for candle in candles:
            if len(candle) < 6:
                continue
            ts, o, h, l, c, v = candle[:6]
            dt_str = datetime.fromtimestamp(int(ts), tz=IST).date().isoformat()
            prices.append(
                DailyPrice(
                    instrument_id=instrument.id,
                    date=dt_str,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=int(v),
                    adjusted_close=float(c),
                    source=self.name,
                    raw_data={"candle": candle},
                )
            )
        return prices

    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        # FYERS symbol master CSV can be downloaded from public.fyers.in/sym_details/NSE_CM.csv
        url = "https://public.fyers.in/sym_details/NSE_CM.csv"
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            lines = resp.text.splitlines()

        results: List[Dict[str, Any]] = []
        q = (query or "").upper().strip()
        for line in lines:
            parts = line.split(",")
            if len(parts) < 10:
                continue
            fyers_sym = parts[9].strip()
            name = parts[1].strip()
            symbol = parts[13].strip() if len(parts) > 13 else fyers_sym.replace("NSE:", "").replace("-EQ", "")
            if q and q not in symbol.upper() and q not in name.upper():
                continue
            results.append(
                {
                    "symbol": symbol,
                    "company_name": name,
                    "exchange": "NSE",
                    "fyers_symbol": fyers_sym,
                }
            )
            if len(results) >= 25:
                break
        return results
