"""Common market data provider interface and rate limiter."""

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from backend.app.models.schemas import Instrument, MarketQuote


class ProviderError(Exception):
    """Base exception for market data provider errors."""


class ProviderNotConfiguredError(ProviderError):
    """Raised when provider API credentials are not configured."""


class ProviderRateLimitError(ProviderError):
    """Raised when provider rate limit is exceeded."""


class ProviderRateLimiter:
    """Token-bucket style rate limiter tracking per-minute and per-day quotas."""

    def __init__(self, provider_name: str, per_minute: int = 30, per_day: int = 5000) -> None:
        self.provider_name = provider_name
        self.per_minute = per_minute
        self.per_day = per_day
        self._minute_calls: List[float] = []
        self._day_calls: List[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self._minute_calls = [t for t in self._minute_calls if now - t < 60.0]
            self._day_calls = [t for t in self._day_calls if now - t < 86400.0]

            if len(self._day_calls) >= self.per_day:
                raise ProviderRateLimitError(f"{self.provider_name} daily quota ({self.per_day}) reached")

            if len(self._minute_calls) >= self.per_minute:
                wait_for = 60.0 - (now - self._minute_calls[0]) + 0.05
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
                now = time.monotonic()
                self._minute_calls = [t for t in self._minute_calls if now - t < 60.0]

            self._minute_calls.append(now)
            self._day_calls.append(now)


class MarketDataProvider(ABC):
    """Common interface for all stock and mutual fund market data providers."""

    name: str = "base"

    @abstractmethod
    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        raise NotImplementedError

    @abstractmethod
    async def get_historical(
        self, instrument: Instrument, start_date: str, end_date: str
    ) -> List[Any]:
        raise NotImplementedError

    @abstractmethod
    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        raise NotImplementedError
