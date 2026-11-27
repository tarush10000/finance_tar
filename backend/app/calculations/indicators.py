"""Deterministic technical indicators and risk metrics.

Calculation Version: 1.0.0
Formulas:
- SMA(n) = Sum of last n closes / n
- EMA(t) = alpha * Price(t) + (1 - alpha) * EMA(t-1), alpha = 2 / (n + 1)
- RSI(14) = 100 - 100 / (1 + RS), using Wilder's smoothing (alpha = 1 / 14)
- MACD(12, 26, 9) = EMA(12) - EMA(26), Signal = EMA(9) of MACD
- Volatility = std(daily_returns) * sqrt(252)
- Sharpe = (Annualized Return - Risk-Free Rate) / Annualized Volatility
- Sortino = (Annualized Return - Risk-Free Rate) / Downside Deviation
"""

from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

from backend.app.models.schemas import IndicatorSnapshot


def sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window=window, min_periods=window).mean()


def ema(series: pd.Series, window: int) -> pd.Series:
    return series.ewm(span=window, adjust=False, min_periods=window).mean()


def rsi_wilder(series: pd.Series, period: int = 14) -> pd.Series:
    """Compute RSI using Wilder's smoothing method."""
    if len(series) <= period:
        return pd.Series([np.nan] * len(series), index=series.index)

    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Where avg_loss == 0 and avg_gain > 0 -> RSI = 100; where both 0 -> RSI = 50
    rsi = rsi.where(avg_loss != 0.0, np.where(avg_gain > 0.0, 100.0, 50.0))
    rsi.iloc[:period] = np.nan
    return rsi


def macd(
    series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """Compute MACD line, signal line, and histogram."""
    ema_fast = series.ewm(span=fast, adjust=False, min_periods=fast).mean()
    ema_slow = series.ewm(span=slow, adjust=False, min_periods=slow).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def annualized_volatility(series: pd.Series, trading_days: int = 252) -> Optional[float]:
    if len(series) < 3:
        return None
    rets = series.pct_change().dropna()
    if rets.empty:
        return None
    return float(rets.std(ddof=1) * np.sqrt(trading_days) * 100.0)


def max_drawdown(series: pd.Series) -> Tuple[float, Optional[int], Optional[int]]:
    """Return (max_drawdown_pct as negative/positive magnitude %, peak_idx, trough_idx)."""
    if len(series) < 2:
        return 0.0, None, None
    cum_max = series.cummax()
    dd = (series - cum_max) / cum_max * 100.0
    trough_idx = int(dd.idxmin()) if hasattr(dd.idxmin(), "__int__") else None
    min_dd = float(dd.min())
    return round(abs(min_dd), 2), None, trough_idx


def sharpe_ratio(
    series: pd.Series, risk_free_annual: float = 0.065, trading_days: int = 252
) -> Optional[float]:
    if len(series) < 30:
        return None
    rets = series.pct_change().dropna()
    std = float(rets.std(ddof=1))
    if std == 0.0 or np.isnan(std):
        return None
    ann_ret = float(rets.mean() * trading_days)
    ann_vol = std * np.sqrt(trading_days)
    return round((ann_ret - risk_free_annual) / ann_vol, 3)


def sortino_ratio(
    series: pd.Series, risk_free_annual: float = 0.065, trading_days: int = 252
) -> Optional[float]:
    if len(series) < 30:
        return None
    rets = series.pct_change().dropna()
    rf_daily = risk_free_annual / trading_days
    downside = np.minimum(0.0, rets - rf_daily)
    downside_dev = float(np.sqrt(np.mean(downside ** 2)) * np.sqrt(trading_days))
    if downside_dev == 0.0 or np.isnan(downside_dev):
        return None
    ann_ret = float(rets.mean() * trading_days)
    return round((ann_ret - risk_free_annual) / downside_dev, 3)


def compute_indicator_snapshot(
    instrument_id: str, dates: List[str], closes: List[float]
) -> Optional[IndicatorSnapshot]:
    """Compute latest technical & risk snapshot from full sorted close series."""
    if not dates or len(dates) != len(closes):
        return None

    s = pd.Series(closes, dtype=float)
    s20 = sma(s, 20).iloc[-1]
    s50 = sma(s, 50).iloc[-1]
    s100 = sma(s, 100).iloc[-1]
    s200 = sma(s, 200).iloc[-1]
    e12 = ema(s, 12).iloc[-1]
    e26 = ema(s, 26).iloc[-1]
    r14 = rsi_wilder(s, 14).iloc[-1]
    m_line, sig_line, m_hist = macd(s, 12, 26, 9)

    vol = annualized_volatility(s)
    mdd, _, _ = max_drawdown(s)
    tail_252 = s.iloc[-252:] if len(s) >= 252 else s

    def _clean(v: float) -> Optional[float]:
        return None if pd.isna(v) else round(float(v), 4)

    return IndicatorSnapshot(
        instrument_id=instrument_id,
        date=dates[-1],
        sma_20=_clean(s20),
        sma_50=_clean(s50),
        sma_100=_clean(s100),
        sma_200=_clean(s200),
        ema_12=_clean(e12),
        ema_26=_clean(e26),
        rsi_14=_clean(r14),
        macd=_clean(m_line.iloc[-1]),
        macd_signal=_clean(sig_line.iloc[-1]),
        macd_hist=_clean(m_hist.iloc[-1]),
        volatility_annual=round(vol, 2) if vol is not None else None,
        max_drawdown=mdd,
        high_52w=round(float(tail_252.max()), 4),
        low_52w=round(float(tail_252.min()), 4),
    )
