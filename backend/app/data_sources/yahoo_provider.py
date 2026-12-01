"""Yahoo Finance provider (via the `yfinance` library) for Indian stock quotes, history and search."""

import asyncio
import logging
import os
import tempfile
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import yfinance as yf

from backend.app.data_sources.base import MarketDataProvider, ProviderError, ProviderRateLimiter
from backend.app.models.schemas import DailyPrice, DataFreshness, Instrument, MarketQuote
from backend.app.utils.market_calendar import IST, is_market_open

logger = logging.getLogger(__name__)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # its 404 logging is noise for unknown tickers

try:  # serverless platforms (Vercel) have a read-only filesystem except /tmp
    yf.set_tz_cache_location(os.path.join(tempfile.gettempdir(), "yfinance_tz_cache"))
except Exception:  # pragma: no cover - cosmetic only
    pass


def to_yahoo_symbol(symbol: str, exchange: Optional[str] = "NSE") -> str:
    """Convert a plain Indian symbol (RELIANCE) to its Yahoo ticker (RELIANCE.NS)."""
    sym = symbol.strip().upper()
    if sym.startswith("^") or sym.endswith((".NS", ".BO")):
        return sym
    return f"{sym}{'.BO' if (exchange or 'NSE').upper() == 'BSE' else '.NS'}"


def _num(val: Any) -> Optional[float]:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # drop NaN


class YahooFinanceProvider(MarketDataProvider):
    """Indian equities via Yahoo Finance (`yfinance`). No API key or deployed service needed."""

    name = "yahoo"

    def __init__(self, rate_limiter: Optional[ProviderRateLimiter] = None) -> None:
        self.rate_limiter = rate_limiter or ProviderRateLimiter("yahoo", per_minute=60, per_day=20000)

    @staticmethod
    def resolve_symbol(instrument: Instrument) -> str:
        if instrument.provider_symbols.get("yahoo"):
            return instrument.provider_symbols["yahoo"]
        return to_yahoo_symbol(instrument.symbol, instrument.exchange)

    # -- quote -----------------------------------------------------------
    def _quote_sync(self, symbol: str) -> Dict[str, Optional[float]]:
        ticker = yf.Ticker(symbol)
        out: Dict[str, Optional[float]] = {}
        try:
            fi = ticker.fast_info
            out = {
                "price": _num(fi["last_price"]),
                "prev_close": _num(fi["previous_close"]),
                "open": _num(fi["open"]),
                "high": _num(fi["day_high"]),
                "low": _num(fi["day_low"]),
                "volume": _num(fi["last_volume"]),
            }
        except Exception as exc:
            logger.debug("fast_info failed for %s: %s", symbol, exc)
        if not out.get("price"):
            hist = ticker.history(period="5d", interval="1d", auto_adjust=False)
            hist = hist.dropna(subset=["Close"])
            if hist.empty:
                return {}
            last = hist.iloc[-1]
            out = {
                "price": _num(last["Close"]),
                "prev_close": _num(hist.iloc[-2]["Close"]) if len(hist) > 1 else None,
                "open": _num(last["Open"]),
                "high": _num(last["High"]),
                "low": _num(last["Low"]),
                "volume": _num(last["Volume"]),
            }
        return out

    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()
        try:
            data = await asyncio.to_thread(self._quote_sync, symbol)
        except Exception as exc:
            raise ProviderError(f"Yahoo quote failed for {symbol}: {exc}") from exc
        price = data.get("price")
        if not price or price <= 0:
            raise ProviderError(f"Yahoo returned no price for {symbol}")
        prev = data.get("prev_close")
        change = (price - prev) if prev else None
        change_pct = (change / prev * 100.0) if (change is not None and prev) else None
        return MarketQuote(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            price=price,
            prev_close=prev,
            change=change,
            change_pct=change_pct,
            open=data.get("open"),
            high=data.get("high"),
            low=data.get("low"),
            volume=int(data.get("volume") or 0),
            market_timestamp=datetime.now(IST),
            source=self.name,
            freshness=DataFreshness.DELAYED if is_market_open() else DataFreshness.LAST_CLOSE,
            note="Yahoo Finance quotes may be delayed.",
        )

    # -- history ---------------------------------------------------------
    def _history_sync(self, symbol: str, start: str, end: str) -> List[Dict[str, Any]]:
        end_excl = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
        df = yf.Ticker(symbol).history(start=start, end=end_excl, interval="1d", auto_adjust=False)
        rows: List[Dict[str, Any]] = []
        for idx, r in df.iterrows():
            o, h, l, c = _num(r["Open"]), _num(r["High"]), _num(r["Low"]), _num(r["Close"])
            if None in (o, h, l, c):
                continue
            rows.append(
                {
                    "date": idx.date().isoformat(),
                    "open": o, "high": h, "low": l, "close": c,
                    "volume": int(_num(r.get("Volume")) or 0),
                    "adj": _num(r.get("Adj Close")) or c,
                }
            )
        return rows

    async def get_historical(self, instrument: Instrument, start_date: str, end_date: str) -> List[DailyPrice]:
        symbol = self.resolve_symbol(instrument)
        await self.rate_limiter.acquire()
        try:
            rows = await asyncio.to_thread(self._history_sync, symbol, start_date, end_date)
        except Exception as exc:
            raise ProviderError(f"Yahoo history failed for {symbol}: {exc}") from exc
        if not rows:
            raise ProviderError(f"No historical OHLCV returned for {symbol}")
        return [
            DailyPrice(
                instrument_id=instrument.id,
                date=r["date"],
                open=round(r["open"], 4),
                high=round(r["high"], 4),
                low=round(r["low"], 4),
                close=round(r["close"], 4),
                volume=r["volume"],
                adjusted_close=round(r["adj"], 4),
                source=self.name,
            )
            for r in rows
            if start_date <= r["date"] <= end_date
        ]

    async def get_close_series(self, symbol: str, start_date: str, end_date: str) -> List[tuple]:
        """[(iso_date, close)] only. For benchmarks: index history can carry zero opens/volumes in early
        years, which the full OHLCV model (get_historical) rightly rejects but closes don't need."""
        await self.rate_limiter.acquire()
        try:
            rows = await asyncio.to_thread(self._history_sync, symbol, start_date, end_date)
        except Exception as exc:
            raise ProviderError(f"Yahoo history failed for {symbol}: {exc}") from exc
        return [(r["date"], r["close"]) for r in rows if r["close"] and r["close"] > 0 and start_date <= r["date"] <= end_date]

    def _fundamentals_sync(self, symbol: str) -> Optional[Dict[str, Any]]:
        info = yf.Ticker(symbol).info or {}
        if not info.get("currentPrice") and not info.get("regularMarketPrice"):
            return None
        g = info.get
        return {
            "name": g("longName") or g("shortName"), "sector": g("sector"), "industry": g("industry"),
            "roe": _num(g("returnOnEquity")), "debt_equity": _num(g("debtToEquity")),
            "margin": _num(g("profitMargins")), "earnings_growth": _num(g("earningsGrowth")),
            "revenue_growth": _num(g("revenueGrowth")), "pe": _num(g("trailingPE")), "forward_pe": _num(g("forwardPE")),
            "market_cap": _num(g("marketCap")), "price": _num(g("currentPrice") or g("regularMarketPrice")),
            "high_52w": _num(g("fiftyTwoWeekHigh")),
        }

    async def get_fundamentals(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Key fundamentals for one NSE symbol (Yahoo `info`), or None if Yahoo has nothing usable."""
        await self.rate_limiter.acquire()
        try:
            return await asyncio.to_thread(self._fundamentals_sync, to_yahoo_symbol(symbol))
        except Exception as exc:
            logger.info("Yahoo fundamentals failed for %s: %s", symbol, exc)
            return None

    # -- search / metadata -----------------------------------------------
    def _info_sync(self, symbol: str) -> Optional[Dict[str, Any]]:
        t = yf.Ticker(symbol)
        hist = t.history(period="5d", interval="1d")
        if hist.dropna(subset=["Close"]).empty:
            return None
        name = None
        try:
            info = t.info
            name = info.get("longName") or info.get("shortName")
        except Exception:
            pass
        return {"symbol": symbol, "name": name or symbol.split(".")[0]}

    async def lookup(self, symbol: str, exchange: str = "NSE") -> Optional[Dict[str, Any]]:
        """Validate a ticker exists on Yahoo; returns {symbol, name} or None."""
        await self.rate_limiter.acquire()
        try:
            return await asyncio.to_thread(self._info_sync, to_yahoo_symbol(symbol, exchange))
        except Exception as exc:
            logger.info("Yahoo lookup failed for %s: %s", symbol, exc)
            return None

    def _search_sync(self, query: str) -> List[Dict[str, Any]]:
        quotes = yf.Search(query, max_results=10, news_count=0).quotes
        results = []
        for q in quotes:
            sym = q.get("symbol", "")
            if sym.endswith((".NS", ".BO")) and q.get("quoteType", "EQUITY") in ("EQUITY", "ETF"):
                results.append(
                    {
                        "symbol": sym,
                        "name": q.get("longname") or q.get("shortname") or sym,
                        "exchange": "BSE" if sym.endswith(".BO") else "NSE",
                    }
                )
        return results

    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []
        await self.rate_limiter.acquire()
        try:
            return await asyncio.to_thread(self._search_sync, query)
        except Exception as exc:
            logger.info("Yahoo search failed for %s: %s", query, exc)
            return []
