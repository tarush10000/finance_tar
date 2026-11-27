"""Unit tests for data validation and NSE market calendar."""

from datetime import date

from backend.app.ingestion.validator import validate_daily_prices, validate_fund_navs
from backend.app.models.schemas import DailyPrice, FundNav
from backend.app.utils.market_calendar import expected_trading_days, is_trading_day


def test_nse_calendar_holidays_and_weekends():
    # Saturday & Sunday
    assert is_trading_day(date(2026, 11, 28)) is False
    assert is_trading_day(date(2026, 11, 29)) is False
    # Republic Day 2026-01-26 (Monday) is a holiday
    assert is_trading_day(date(2026, 1, 26)) is False
    # Normal trading Friday 2026-11-27
    assert is_trading_day(date(2026, 11, 27)) is True

    days = expected_trading_days(date(2026, 1, 23), date(2026, 1, 27))
    assert "2026-01-26" not in days
    assert "2026-01-23" in days
    assert "2026-01-27" in days


def test_daily_price_validation_rejects_bad_and_duplicates():
    p1 = DailyPrice(
        instrument_id="stock_nse_tcs",
        date="2026-11-25",
        open=100.0,
        high=105.0,
        low=98.0,
        close=102.0,
        volume=1000,
        source="fyers",
    )
    p_dup = DailyPrice(
        instrument_id="stock_nse_tcs",
        date="2026-11-25",
        open=100.0,
        high=105.0,
        low=98.0,
        close=102.0,
        volume=1000,
        source="fyers",
    )
    p_bad_range = DailyPrice(
        instrument_id="stock_nse_tcs",
        date="2026-11-26",
        open=100.0,
        high=101.0,
        low=98.0,
        close=110.0,  # close > high -> invalid
        volume=1000,
        source="fyers",
    )
    valid, warnings = validate_daily_prices([p1, p_dup, p_bad_range])
    assert len(valid) == 1
    assert len(warnings) == 2


def test_fund_nav_validation():
    n1 = FundNav(instrument_id="mf_119551", date="2026-11-25", nav=117.5, source="mfapi")
    n2 = FundNav(instrument_id="mf_119551", date="2026-11-25", nav=117.6, source="mfapi")
    valid, warnings = validate_fund_navs([n1, n2])
    assert len(valid) == 1
    assert len(warnings) == 1
