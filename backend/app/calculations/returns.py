"""Deterministic financial return calculations (XIRR, CAGR, Absolute Return, Rolling Returns).

Calculation Version: 1.0.0
"""

from datetime import date
from typing import Dict, List, Optional, Tuple

import numpy as np


def calculate_absolute_return(invested: float, current_value: float) -> float:
    """Absolute return percentage: (current - invested) / invested * 100."""
    if invested <= 0:
        return 0.0
    return ((current_value - invested) / invested) * 100.0


def calculate_cagr(start_value: float, end_value: float, years: float) -> Optional[float]:
    """Compound Annual Growth Rate as a decimal (e.g. 0.12 for 12%)."""
    if start_value <= 0 or end_value <= 0 or years <= 0:
        return None
    return float((end_value / start_value) ** (1.0 / years) - 1.0)


def _xnpv(rate: float, cashflows: List[Tuple[date, float]]) -> float:
    d0 = cashflows[0][0]
    total = 0.0
    for dt, cf in cashflows:
        years = (dt - d0).days / 365.0
        total += cf / ((1.0 + rate) ** years)
    return total


def _xnpv_derivative(rate: float, cashflows: List[Tuple[date, float]]) -> float:
    d0 = cashflows[0][0]
    total = 0.0
    for dt, cf in cashflows:
        years = (dt - d0).days / 365.0
        if years == 0:
            continue
        total -= years * cf / ((1.0 + rate) ** (years + 1.0))
    return total


def calculate_xirr(
    cashflows: List[Tuple[date, float]],
    guess: float = 0.1,
    max_iter: int = 100,
    tol: float = 1e-7,
) -> Optional[float]:
    """Calculate annualized XIRR using Newton-Raphson with bisection fallback.

    Convention: Outflows (investments) are negative, inflows (redemptions/current value) are positive.
    Returns annualized rate as decimal (e.g. 0.1408 for 14.08%), or None if unsolvable.
    """
    if len(cashflows) < 2:
        return None

    sorted_cf = sorted(cashflows, key=lambda x: x[0])
    has_pos = any(cf > 0 for _, cf in sorted_cf)
    has_neg = any(cf < 0 for _, cf in sorted_cf)
    if not (has_pos and has_neg):
        return None

    # All on same date -> cannot annualize
    if sorted_cf[0][0] == sorted_cf[-1][0]:
        return None

    rate = guess
    for _ in range(max_iter):
        if rate <= -0.9999:
            break
        val = _xnpv(rate, sorted_cf)
        if abs(val) < tol:
            return float(rate)
        deriv = _xnpv_derivative(rate, sorted_cf)
        if abs(deriv) < 1e-12:
            break
        next_rate = rate - val / deriv
        if next_rate <= -0.9999 or next_rate > 100.0:
            break
        if abs(next_rate - rate) < tol:
            return float(next_rate)
        rate = next_rate

    # Bisection fallback over [-0.99, 10.0]
    low, high = -0.99, 10.0
    f_low = _xnpv(low, sorted_cf)
    f_high = _xnpv(high, sorted_cf)
    if f_low * f_high > 0:
        return None

    for _ in range(120):
        mid = (low + high) / 2.0
        f_mid = _xnpv(mid, sorted_cf)
        if abs(f_mid) < tol or (high - low) / 2.0 < tol:
            return float(mid)
        if f_low * f_mid < 0:
            high = mid
            f_high = f_mid
        else:
            low = mid
            f_low = f_mid
    return float((low + high) / 2.0)


def calculate_rolling_returns(
    dates: List[str], values: List[float], window_days: int = 365
) -> Dict[str, Optional[float]]:
    """Compute min, max, median, and latest annualized rolling returns (%) for a given window."""
    if len(dates) < 2 or len(dates) != len(values):
        return {"min": None, "max": None, "median": None, "latest": None}

    parsed_dates = [date.fromisoformat(d) for d in dates]
    rolling_pcts: List[float] = []

    j = 0
    for i in range(len(parsed_dates)):
        target_start = parsed_dates[i].toordinal() - window_days
        while j < i and parsed_dates[j].toordinal() < target_start:
            j += 1
        # Find closest prior point within tolerance
        if j < i and (parsed_dates[i] - parsed_dates[j]).days >= int(window_days * 0.9):
            start_val = values[j]
            end_val = values[i]
            years = (parsed_dates[i] - parsed_dates[j]).days / 365.0
            cagr = calculate_cagr(start_val, end_val, years)
            if cagr is not None:
                rolling_pcts.append(cagr * 100.0)

    if not rolling_pcts:
        return {"min": None, "max": None, "median": None, "latest": None}

    arr = np.array(rolling_pcts, dtype=float)
    return {
        "min": round(float(np.min(arr)), 2),
        "max": round(float(np.max(arr)), 2),
        "median": round(float(np.median(arr)), 2),
        "latest": round(float(arr[-1]), 2),
    }
