"""Adapter for 0xramm/Indian-Stock-Market-API (quotes, batch, search) + Yahoo Finance OHLCV history."""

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


class IndianStockApiProvider(MarketDataProvider):
    """Adapter for https://github.com/0xramm/Indian-Stock-Market-API."""

    name = "indian_stock_api"
    YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"

    def __init__(self, rate_limiter: Optional[ProviderRateLimiter] = None) -> None:
        self.rate_limiter = rate_limiter or ProviderRateLimiter("indian_stock_api", per_minute=40, per_day=5000)

    @staticmethod
    def _base_url() -> str:
        url = get_settings().indian_stock_api_base_url.strip().rstrip("/")
        if not url:
            raise ProviderNotConfiguredError(
                "INDIAN_STOCK_API_BASE_URL is not configured in .env"
            )
        return url

    @staticmethod
    def resolve_symbol(instrument: Instrument) -> str:
        if "indian_stock_api" in instrument.provider_symbols:
            return instrument.provider_symbols["indian_stock_api"]
        exch = (instrument.exchange or "NSE").upper()
        suffix = ".BO" if exch == "BSE" else ".NS"
        sym = instrument.symbol.upper()
        return sym if sym.endswith((".NS", ".BO")) else f"{sym}{suffix}"

    @staticmethod
    def _extract_num(val: Any) -> Optional[float]:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, dict) and "value" in val:
            try:
                return float(val["value"])
            except (TypeError, ValueError):
                return None
        try:
            return float(str(val).replace(",", ""))
        except (TypeError, ValueError):
            return None

    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        base_url = self._base_url()
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{base_url}/stock",
                params={"symbol": symbol, "res": "num"},
            )
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        price = self._extract_num(
            data.get("current_price") or data.get("last_price") or data.get("price")
        )
        if not price or price <= 0:
            raise ProviderError(f"IndianStockAPI returned invalid price for {symbol}: {payload}")

        prev_close = self._extract_num(data.get("previous_close") or data.get("prev_close"))
        change = self._extract_num(data.get("change"))
        change_pct = self._extract_num(data.get("percent_change") or data.get("change_percent"))
        freshness = DataFreshness.LIVE if is_market_open() else DataFreshness.LAST_CLOSE

        return MarketQuote(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            price=price,
            prev_close=prev_close,
            change=change,
            change_pct=change_pct,
            open=self._extract_num(data.get("open")),
            high=self._extract_num(data.get("day_high") or data.get("high")),
            low=self._extract_num(data.get("day_low") or data.get("low")),
            volume=int(self._extract_num(data.get("volume")) or 0),
            market_timestamp=datetime.now(IST),
            source=self.name,
            freshness=freshness,
        )

    async def get_quotes_batch(self, instruments: List[Instrument]) -> Dict[str, MarketQuote]:
        if not instruments:
            return {}
        base_url = self._base_url()
        sym_map = {self.resolve_symbol(inst): inst for inst in instruments}
        await self.rate_limiter.acquire()

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                f"{base_url}/stock/list",
                params={"symbols": ",".join(sym_map.keys()), "res": "num"},
            )
            resp.raise_for_status()
            payload = resp.json()

        items = payload.get("stocks", payload.get("data", payload))
        if isinstance(items, dict):
            items = list(items.values())
        if not isinstance(items, list):
            return {}

        freshness = DataFreshness.LIVE if is_market_open() else DataFreshness.LAST_CLOSE
        results: Dict[str, MarketQuote] = {}
        for item in items:
            sym = item.get("symbol") or ""
            inst = sym_map.get(sym) or sym_map.get(f"{sym}.NS")
            if not inst:
                continue
            price = self._extract_num(item.get("current_price") or item.get("last_price") or item.get("price"))
            if not price or price <= 0:
                continue
            results[inst.id] = MarketQuote(
                instrument_id=inst.id,
                symbol=inst.symbol,
                price=price,
                prev_close=self._extract_num(item.get("previous_close")),
                change=self._extract_num(item.get("change")),
                change_pct=self._extract_num(item.get("percent_change")),
                market_timestamp=datetime.now(IST),
                source=self.name,
                freshness=freshness,
            )
        return results

    async def get_historical(
        self, instrument: Instrument, start_date: str, end_date: str
    ) -> List[DailyPrice]:
        """Fetch daily OHLCV via Yahoo Finance chart endpoint (underlying source of Indian-Stock-Market-API)."""
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()

        p1 = int(datetime.fromisoformat(start_date).replace(tzinfo=IST).timestamp())
        p2 = int(datetime.fromisoformat(end_date).replace(tzinfo=IST).timestamp()) + 86400

        headers = {"User-Agent": "Mozilla/5.0"}
        async with httpx.AsyncClient(timeout=20.0, headers=headers) as client:
            resp = await client.get(
                f"{self.YAHOO_CHART_URL}/{symbol}",
                params={"period1": p1, "period2": p2, "interval": "1d"},
            )
            resp.raise_for_status()
            payload = resp.json()

        result_list = payload.get("chart", {}).get("result") or []
        if not result_list:
            raise ProviderError(f"No historical OHLCV returned for {symbol}")

        chart = result_list[0]
        timestamps = chart.get("timestamp") or []
        quote = (chart.get("indicators", {}).get("quote") or [{}])[0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []
        adj_closes = (chart.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or closes

        prices: List[DailyPrice] = []
        for i, ts in enumerate(timestamps):
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            if None in (o, h, l, c):
                continue
            dt_str = datetime.fromtimestamp(int(ts), tz=IST).date().isoformat()
            if not (start_date <= dt_str <= end_date):
                continue
            prices.append(
                DailyPrice(
                    instrument_id=instrument.id,
                    date=dt_str,
                    open=round(float(o), 4),
                    high=round(float(h), 4),
                    low=round(float(l), 4),
                    close=round(float(c), 4),
                    volume=int(volumes[i] or 0),
                    adjusted_close=round(float(adj_closes[i] or c), 4),
                    source=self.name,
                )
            )
        return prices

    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []
        base_url = self._base_url()
        await self.rate_limiter.acquire()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{base_url}/search", params={"q": query})
            resp.raise_for_status()
            payload = resp.json()
        return payload if isinstance(payload, list) else payload.get("results", [])
