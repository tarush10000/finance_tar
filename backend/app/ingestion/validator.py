"""Data validation and quarantine rules for market prices and mutual fund NAVs."""

import logging
from dataclasses import dataclass
from typing import List, Tuple

from backend.app.models.schemas import DailyPrice, FundNav

logger = logging.getLogger(__name__)


@dataclass
class ValidationReport:
    valid_count: int
    rejected_count: int
    warnings: List[str]


def validate_daily_prices(prices: List[DailyPrice]) -> Tuple[List[DailyPrice], List[str]]:
    """Validate OHLCV integrity, detect duplicate dates, and flag suspicious jumps."""
    seen_dates: set[str] = set()
    valid: List[DailyPrice] = []
    warnings: List[str] = []

    sorted_prices = sorted(prices, key=lambda p: p.date)
    prev_close: float | None = None

    for p in sorted_prices:
        if p.date in seen_dates:
            warnings.append(f"Duplicate date rejected: {p.instrument_id} {p.date}")
            continue
        if p.open <= 0 or p.high <= 0 or p.low <= 0 or p.close <= 0:
            warnings.append(f"Non-positive price rejected: {p.instrument_id} {p.date}")
            continue
        if p.high < p.low:
            warnings.append(f"High < Low rejected: {p.instrument_id} {p.date}")
            continue
        if not (p.low <= p.open <= p.high and p.low <= p.close <= p.high):
            warnings.append(f"Open/Close outside High-Low range rejected: {p.instrument_id} {p.date}")
            continue
        if p.volume < 0:
            warnings.append(f"Negative volume rejected: {p.instrument_id} {p.date}")
            continue

        if prev_close and prev_close > 0:
            pct_move = abs(p.close - prev_close) / prev_close
            if pct_move > 0.50:
                warnings.append(
                    f"Suspicious move ({pct_move:.1%}) on {p.instrument_id} {p.date}; check for split/bonus"
                )

        seen_dates.add(p.date)
        valid.append(p)
        prev_close = p.close

    return valid, warnings


def validate_fund_navs(navs: List[FundNav]) -> Tuple[List[FundNav], List[str]]:
    """Validate NAV positivity and uniqueness by date."""
    seen_dates: set[str] = set()
    valid: List[FundNav] = []
    warnings: List[str] = []

    for n in sorted(navs, key=lambda x: x.date):
        if n.date in seen_dates:
            warnings.append(f"Duplicate NAV date rejected: {n.instrument_id} {n.date}")
            continue
        if n.nav <= 0:
            warnings.append(f"Non-positive NAV rejected: {n.instrument_id} {n.date}")
            continue
        seen_dates.add(n.date)
        valid.append(n)

    return valid, warnings
