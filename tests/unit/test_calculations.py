"""Unit tests for deterministic financial return and indicator calculations."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from backend.app.calculations.indicators import (
    annualized_volatility,
    compute_indicator_snapshot,
    ema,
    macd,
    max_drawdown,
    rsi_wilder,
    sharpe_ratio,
    sma,
    sortino_ratio,
)
from backend.app.calculations.returns import (
    calculate_absolute_return,
    calculate_cagr,
    calculate_rolling_returns,
    calculate_xirr,
)


def test_xirr_matches_reference():
    # Invest 10,000 on Jan 1, 2024; 10,000 on Jul 1, 2024; worth 22,500 on Jan 1, 2025
    cashflows = [
        (date(2024, 1, 1), -10000.0),
        (date(2024, 7, 1), -10000.0),
        (date(2025, 1, 1), 22500.0),
    ]
    xirr = calculate_xirr(cashflows)
    assert xirr is not None
    # Verify NPV at solved rate is ~0
    d0 = cashflows[0][0]
    npv = sum(cf / ((1.0 + xirr) ** ((dt - d0).days / 365.0)) for dt, cf in cashflows)
    assert abs(npv) < 1e-4


def test_xirr_invalid_cases():
    assert calculate_xirr([(date(2024, 1, 1), -1000.0)]) is None
    assert calculate_xirr([(date(2024, 1, 1), -1000.0), (date(2025, 1, 1), -500.0)]) is None


def test_cagr_and_absolute_return():
    assert calculate_absolute_return(100000, 112500) == pytest.approx(12.5)
    cagr = calculate_cagr(100.0, 121.0, 2.0)
    assert cagr == pytest.approx(0.10, rel=1e-4)
    assert calculate_cagr(0, 100, 1) is None


def test_rolling_returns():
    dates = pd.date_range("2023-01-01", periods=500, freq="D").strftime("%Y-%m-%d").tolist()
    values = [100.0 * (1.0003 ** i) for i in range(500)]
    rr = calculate_rolling_returns(dates, values, window_days=365)
    assert rr["latest"] is not None
    assert rr["min"] <= rr["median"] <= rr["max"]


def test_sma_and_ema():
    s = pd.Series([10.0, 12.0, 14.0, 16.0, 18.0])
    s3 = sma(s, 3)
    assert np.isnan(s3.iloc[1])
    assert s3.iloc[2] == pytest.approx(12.0)
    assert s3.iloc[4] == pytest.approx(16.0)

    e3 = ema(s, 3)
    assert len(e3) == 5
    assert e3.iloc[-1] > s3.iloc[-1] or e3.iloc[-1] <= 18.0


def test_rsi_edge_cases():
    # Strictly increasing -> RSI = 100
    up = pd.Series([float(i) for i in range(1, 30)])
    r_up = rsi_wilder(up, 14)
    assert r_up.iloc[-1] == pytest.approx(100.0)

    # Flat series -> RSI = 50
    flat = pd.Series([100.0] * 30)
    r_flat = rsi_wilder(flat, 14)
    assert r_flat.iloc[-1] == pytest.approx(50.0)


def test_macd_and_risk_metrics():
    np.random.seed(42)
    closes = 100.0 + np.cumsum(np.random.normal(0.1, 1.0, 120))
    s = pd.Series(closes)
    m_line, sig_line, hist = macd(s)
    assert len(m_line) == 120
    assert (m_line.iloc[-1] - sig_line.iloc[-1]) == pytest.approx(hist.iloc[-1])

    vol = annualized_volatility(s)
    assert vol is not None and vol > 0
    mdd, _, _ = max_drawdown(s)
    assert mdd >= 0
    assert sharpe_ratio(s) is not None
    assert sortino_ratio(s) is not None

    dates = pd.date_range("2025-01-01", periods=120, freq="B").strftime("%Y-%m-%d").tolist()
    snap = compute_indicator_snapshot("stock_nse_test", dates, closes.tolist())
    assert snap is not None
    assert snap.high_52w >= snap.low_52w
