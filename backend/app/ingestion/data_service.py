"""Centralized market data ingestion and caching service.

All consumers (portfolio, watchlist, alert engine, chart generator) must use this service
instead of calling external market data providers directly.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.app.cache.memory_cache import RequestDeduplicator, TTLCache
from backend.app.config import get_settings
from backend.app.data_sources.base import MarketDataProvider, ProviderError, ProviderNotConfiguredError
from backend.app.data_sources.fyers_provider import FyersProvider
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider
from backend.app.data_sources.mfapi_provider import MfapiProvider
from backend.app.database.repositories import (
    InstrumentRepository,
    NavRepository,
    PriceRepository,
    SyncMetadataRepository,
)
from backend.app.ingestion.validator import validate_daily_prices, validate_fund_navs
from backend.app.models.schemas import (
    DailyPrice,
    DataFreshness,
    FundNav,
    Instrument,
    InstrumentType,
    MarketQuote,
    SyncMetadata,
)
from backend.app.utils.market_calendar import (
    IST,
    expected_trading_days,
    latest_trading_day,
    today_ist,
)

logger = logging.getLogger(__name__)


class MarketDataService:
    """Centralized data service implementing MongoDB-first incremental caching."""

    def __init__(
        self,
        db: Any,
        stock_provider: Optional[MarketDataProvider] = None,
        fyers_provider: Optional[MarketDataProvider] = None,
        mfapi_provider: Optional[MfapiProvider] = None,
    ) -> None:
        self.db = db
        self.instruments = InstrumentRepository(db)
        self.prices = PriceRepository(db)
        self.navs = NavRepository(db)
        self.sync_meta = SyncMetadataRepository(db)
        settings = get_settings()
        if stock_provider is not None:
            self.stock_provider: MarketDataProvider = stock_provider
        elif fyers_provider is not None:
            self.stock_provider = fyers_provider
        elif settings.is_fyers_configured and settings.use_fyers:
            self.stock_provider = FyersProvider()
        else:
            self.stock_provider = YahooFinanceProvider()
        self.mfapi = mfapi_provider or MfapiProvider()
        self.quote_cache = TTLCache(default_ttl_seconds=60)
        self.dedup = RequestDeduplicator()

    async def get_historical_prices(
        self,
        instrument: Instrument,
        start_date: str,
        end_date: str,
        force_refresh: bool = False,
    ) -> Tuple[List[DailyPrice], DataFreshness, List[str]]:
        """Retrieve stock OHLCV from MongoDB, fetching only missing dates from provider."""
        if instrument.type != InstrumentType.STOCK:
            raise ValueError("get_historical_prices only supports STOCK instruments")

        dedup_key = f"hist_stock:{instrument.id}:{start_date}:{end_date}:{force_refresh}"
        return await self.dedup.coalesce(
            dedup_key,
            lambda: self._get_historical_prices_impl(instrument, start_date, end_date, force_refresh),
        )

    async def _get_historical_prices_impl(
        self,
        instrument: Instrument,
        start_date: str,
        end_date: str,
        force_refresh: bool,
    ) -> Tuple[List[DailyPrice], DataFreshness, List[str]]:
        warnings: List[str] = []
        existing = await self.prices.get_series(instrument.id, start_date, end_date)
        existing_dates = {p.date for p in existing}

        s_date = date.fromisoformat(start_date)
        e_date = min(date.fromisoformat(end_date), latest_trading_day(today_ist()))
        expected = expected_trading_days(s_date, e_date)
        missing_dates = [d for d in expected if d not in existing_dates]

        if not missing_dates and not force_refresh:
            return existing, DataFreshness.LAST_CLOSE, warnings

        fetch_start = min(missing_dates) if missing_dates and not force_refresh else start_date
        fetch_end = max(missing_dates) if missing_dates and not force_refresh else end_date

        try:
            fetched = await self.stock_provider.get_historical(instrument, fetch_start, fetch_end)
            valid, val_warnings = validate_daily_prices(fetched)
            warnings.extend(val_warnings)
            inserted = await self.prices.bulk_upsert(valid)
            await self.sync_meta.upsert(
                SyncMetadata(
                    sync_key=f"{instrument.id}:{self.stock_provider.name}:daily_prices",
                    instrument_id=instrument.id,
                    provider=self.stock_provider.name,
                    data_type="daily_prices",
                    last_synced_date=valid[-1].date if valid else None,
                    status="OK",
                    records_synced=inserted,
                )
            )
            freshness = DataFreshness.LAST_CLOSE
        except (ProviderNotConfiguredError, ProviderError, Exception) as exc:
            logger.warning("Stock historical fetch failed for %s: %s", instrument.id, exc)
            warnings.append(f"Provider unavailable ({exc}); serving cached data.")
            await self.sync_meta.upsert(
                SyncMetadata(
                    sync_key=f"{instrument.id}:{self.stock_provider.name}:daily_prices",
                    instrument_id=instrument.id,
                    provider=self.stock_provider.name,
                    data_type="daily_prices",
                    status="ERROR",
                    error_message=str(exc),
                )
            )
            freshness = DataFreshness.STALE if existing else DataFreshness.UNAVAILABLE

        series = await self.prices.get_series(instrument.id, start_date, end_date)
        return series, freshness, warnings

    async def get_historical_navs(
        self,
        instrument: Instrument,
        start_date: str,
        end_date: str,
        force_refresh: bool = False,
    ) -> Tuple[List[FundNav], DataFreshness, List[str]]:
        """Retrieve mutual fund NAVs from MongoDB, fetching missing history from MFapi."""
        if instrument.type != InstrumentType.MUTUAL_FUND:
            raise ValueError("get_historical_navs only supports MUTUAL_FUND instruments")

        dedup_key = f"hist_mf:{instrument.id}:{start_date}:{end_date}:{force_refresh}"
        return await self.dedup.coalesce(
            dedup_key,
            lambda: self._get_historical_navs_impl(instrument, start_date, end_date, force_refresh),
        )

    async def _get_historical_navs_impl(
        self,
        instrument: Instrument,
        start_date: str,
        end_date: str,
        force_refresh: bool,
    ) -> Tuple[List[FundNav], DataFreshness, List[str]]:
        warnings: List[str] = []
        existing = await self.navs.get_series(instrument.id, start_date, end_date)
        latest_expected = latest_trading_day(today_ist() - timedelta(days=1)).isoformat()

        needs_fetch = force_refresh or not existing or existing[-1].date < latest_expected

        # Partly cached history (e.g. only the last year) must be backfilled when a longer range is asked
        # for. A fund younger than the range would otherwise be re-fetched forever, so remember the attempt.
        backfill_key = f"{instrument.id}:{self.mfapi.name}:fund_nav_backfill"
        backfill = False
        if existing and not force_refresh and existing[0].date > (date.fromisoformat(start_date) + timedelta(days=10)).isoformat():
            marker = await self.sync_meta.get(backfill_key)
            if not marker or (marker.last_synced_date or "") > start_date:
                backfill = True
                needs_fetch = True

        if not needs_fetch:
            return existing, DataFreshness.LAST_CLOSE, warnings

        fetch_start = (
            (date.fromisoformat(existing[-1].date) + timedelta(days=1)).isoformat()
            if existing and not force_refresh and not backfill
            else start_date
        )

        try:
            fetched = await self.mfapi.get_historical(instrument, fetch_start, end_date)
            valid, val_warnings = validate_fund_navs(fetched)
            warnings.extend(val_warnings)
            inserted = await self.navs.bulk_upsert(valid)
            await self.sync_meta.upsert(
                SyncMetadata(
                    sync_key=f"{instrument.id}:{self.mfapi.name}:fund_nav",
                    instrument_id=instrument.id,
                    provider=self.mfapi.name,
                    data_type="fund_nav",
                    last_synced_date=valid[-1].date if valid else (existing[-1].date if existing else None),
                    status="OK",
                    records_synced=inserted,
                )
            )
            freshness = DataFreshness.LAST_CLOSE
            if backfill:
                await self.sync_meta.upsert(
                    SyncMetadata(
                        sync_key=backfill_key,
                        instrument_id=instrument.id,
                        provider=self.mfapi.name,
                        data_type="fund_nav_backfill",
                        last_synced_date=start_date,  # earliest date we have asked for
                        status="OK",
                        records_synced=inserted,
                    )
                )
        except Exception as exc:
            logger.warning("MFapi historical fetch failed for %s: %s", instrument.id, exc)
            warnings.append(f"Provider unavailable ({exc}); serving cached data.")
            await self.sync_meta.upsert(
                SyncMetadata(
                    sync_key=f"{instrument.id}:{self.mfapi.name}:fund_nav",
                    instrument_id=instrument.id,
                    provider=self.mfapi.name,
                    data_type="fund_nav",
                    status="ERROR",
                    error_message=str(exc),
                )
            )
            freshness = DataFreshness.STALE if existing else DataFreshness.UNAVAILABLE

        series = await self.navs.get_series(instrument.id, start_date, end_date)
        return series, freshness, warnings

    async def get_latest_quote(self, instrument: Instrument) -> MarketQuote:
        """Return latest quote from short-lived cache, provider, or MongoDB fallback."""
        cache_key = f"quote:{instrument.id}"
        cached = self.quote_cache.get(cache_key)
        if cached is not None:
            return cached

        async def _fetch() -> MarketQuote:
            try:
                if instrument.type == InstrumentType.STOCK:
                    quote = await self.stock_provider.get_quote(instrument)
                else:
                    quote = await self.mfapi.get_quote(instrument)
                self.quote_cache.set(cache_key, quote)
                return quote
            except Exception as exc:
                logger.info("Live quote fallback to DB for %s: %s", instrument.id, exc)
                if instrument.type == InstrumentType.STOCK:
                    latest = await self.prices.get_latest(instrument.id)
                    if latest:
                        return MarketQuote(
                            instrument_id=instrument.id,
                            symbol=instrument.symbol,
                            price=latest.close,
                            open=latest.open,
                            high=latest.high,
                            low=latest.low,
                            volume=latest.volume,
                            market_timestamp=datetime.fromisoformat(latest.date).replace(tzinfo=IST),
                            source=latest.source,
                            freshness=DataFreshness.STALE,
                            note=f"Serving cached close ({latest.date}); provider unavailable.",
                        )
                else:
                    latest_nav = await self.navs.get_latest(instrument.id)
                    if latest_nav:
                        return MarketQuote(
                            instrument_id=instrument.id,
                            symbol=instrument.scheme_code or instrument.symbol,
                            price=latest_nav.nav,
                            market_timestamp=datetime.fromisoformat(latest_nav.date).replace(tzinfo=IST),
                            source=latest_nav.source,
                            freshness=DataFreshness.STALE,
                            note=f"Serving cached NAV ({latest_nav.date}); provider unavailable.",
                        )
                return MarketQuote(
                    instrument_id=instrument.id,
                    symbol=instrument.symbol,
                    price=0.0,
                    source="none",
                    freshness=DataFreshness.UNAVAILABLE,
                    note="No market data available.",
                )

        return await self.dedup.coalesce(cache_key, _fetch)
