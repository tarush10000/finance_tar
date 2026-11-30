"""Fund scorecard: a handful of plain, explainable checks instead of an opaque score.

Every check is a yes / no / can't-tell with a one-line reason, so you can see *why* a fund looks good or
not. The checks encode the usual long-term tests: does it beat its benchmark after costs, does it do so
consistently (not just in one lucky stretch), does it earn that return without extra risk, does it fall
less than the market in bad months, and is it cheap and in the Direct plan.

Benchmarks are NSE index ETFs from Yahoo (e.g. NIFTYBEES for Nifty 50). Past performance does not
predict the future; this is a screening aid, not advice.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from backend.app.calculations.indicators import annualized_volatility, max_drawdown, sharpe_ratio

ACTIVE_TER_MAX = 1.0   # % a year, Direct plan, active equity
INDEX_TER_MAX = 0.30   # % a year, Direct plan, index fund
TRACKING_MAX = 1.5     # % a year gap to the index for an index fund
BEAT_SHARE_MIN = 60.0  # % of rolling 3Y windows the fund should beat its benchmark
MIN_HISTORY_YEARS = 3.0


_FOREIGN = re.compile(r"\b(us|usa|overseas|global|international|nasdaq|s&p|world|china|japan|europe|fof|feeder)\b|fund of fund")

# Some benchmark series are plain price indices, which leave out the dividends a fund's NAV collects.
# Checked against real index funds (3-5Y CAGR, Nov 2026):
#   * NIFTYBEES / JUNIORBEES / MOM100 are accumulating ETFs: Nifty 50 / Next 50 / Midcap 100 index funds
#     track them within about -0.5%..+0.7%, i.e. their own cost. No adjustment needed.
#   * NIFTYSMLCAP250.NS is a raw price index: Smallcap 250 index funds beat it by +0.3%..+0.7% *after* costs,
#     so about 0.9% a year of dividends is missing. Add it back.
DIVIDEND_YIELD_PCT = {"NIFTYSMLCAP250.NS": 0.9}


def is_foreign_or_fof(category: Optional[str], name: str) -> bool:
    return bool(_FOREIGN.search(f"{category or ''} {name}".lower()))


def benchmark_for(category: Optional[str], name: str) -> Optional[Tuple[str, str]]:
    """(yahoo symbol, label) for the index this fund should be judged against, or None."""
    text = f"{category or ''} {name}".lower()
    if is_foreign_or_fof(category, name):
        return None  # judging an overseas fund against Nifty would be meaningless
    if "gold" in text:
        return "GOLDBEES.NS", "Gold (GOLDBEES ETF)"
    if "equity" not in (category or "").lower() and "index" not in text and "elss" not in text:
        return None
    if "next 50" in text:
        return "JUNIORBEES.NS", "Nifty Next 50"
    if "small" in text:
        return "NIFTYSMLCAP250.NS", "Nifty Smallcap 250"
    if "mid" in text and "large" not in text:
        return "MOM100.NS", "Nifty Midcap 100"  # longest-running midcap ETF on Yahoo (since 2011)
    return "NIFTYBEES.NS", "Nifty 50"


def _with_dividends(s: pd.Series, yield_pct: float) -> pd.Series:
    """Approximate total-return series: grow a price series by a steady dividend yield."""
    if not yield_pct or s.empty:
        return s
    years = (s.index - s.index[0]).days / 365.25
    return s * np.power(1.0 + yield_pct / 100.0, years)


def fund_kind(category: Optional[str], name: str) -> str:
    text = f"{category or ''} {name}".lower()
    if is_foreign_or_fof(category, name):
        return "other"
    if "index" in text or " etf" in text:
        return "index"
    if "equity" in text or "elss" in text:
        return "active_equity"
    return "other"


def _series(dates: List[str], values: List[float]) -> pd.Series:
    s = pd.Series(values, index=pd.to_datetime(dates), dtype=float)
    return s[~s.index.duplicated()].sort_index().dropna()


def _cagr(s: pd.Series, years: int) -> Optional[float]:
    if s.empty:
        return None
    end = s.index[-1]
    start = end - pd.DateOffset(years=years)
    if s.index[0] > start + pd.Timedelta(days=10):
        return None
    base = s.asof(start)
    if base is None or np.isnan(base) or base <= 0:
        return None
    return float((s.iloc[-1] / base) ** (1.0 / years) - 1.0) * 100.0


def _rolling_3y(s: pd.Series) -> pd.Series:
    """Annualised 3-year return for every date that has 3 years of history behind it."""
    idx = s.index[s.index >= s.index[0] + pd.DateOffset(years=3)]
    prior = s.asof(idx - pd.DateOffset(years=3))
    prior.index = idx
    return ((s.loc[idx] / prior) ** (1.0 / 3.0) - 1.0) * 100.0


def _monthly(s: pd.Series) -> pd.Series:
    try:
        return s.resample("ME").last()
    except ValueError:  # pandas < 2.2
        return s.resample("M").last()


def _downside_capture(fund: pd.Series, bench: pd.Series, months: int = 36) -> Optional[float]:
    m = pd.concat([_monthly(fund), _monthly(bench)], axis=1, join="inner").dropna().tail(months + 1)
    if len(m) < 13:
        return None
    r = m.pct_change().dropna()
    down = r[r.iloc[:, 1] < 0]
    if len(down) < 4 or down.iloc[:, 1].mean() == 0:
        return None
    return float(down.iloc[:, 0].mean() / down.iloc[:, 1].mean() * 100.0)


def _fmt(v: Optional[float], suffix: str = "%") -> str:
    return "n/a" if v is None else f"{v:.1f}{suffix}"


def build_scorecard(
    name: str,
    category: Optional[str],
    plan: Optional[str],
    fund_dates: List[str],
    fund_navs: List[float],
    bench: Optional[Tuple[str, List[str], List[float]]] = None,  # (label, dates, closes[, dividend yield %])
    bench_yield_pct: float = 0.0,
    ter: Optional[Dict[str, Any]] = None,
    holding_value: Optional[float] = None,
) -> Dict[str, Any]:
    fund = _series(fund_dates, fund_navs)
    kind = fund_kind(category, name)
    out: Dict[str, Any] = {"name": name, "category": category, "plan": plan, "kind": kind, "checks": []}
    if len(fund) < 30:
        out.update(verdict="Not enough data", passed=0, total=0, age_years=0.0)
        return out

    age = (fund.index[-1] - fund.index[0]).days / 365.25
    out["age_years"] = round(age, 1)
    out["returns"] = {f"{y}Y": _cagr(fund, y) for y in (1, 3, 5)}

    b_series = _with_dividends(_series(bench[1], bench[2]), bench_yield_pct) if bench else None
    out["benchmark"] = bench[0] if bench else None
    out["bench_yield_pct"] = bench_yield_pct if bench else 0.0
    if b_series is not None and not b_series.empty:
        out["bench_returns"] = {f"{y}Y": _cagr(b_series, y) for y in (1, 3, 5)}

    roll_f = _rolling_3y(fund) if age >= MIN_HISTORY_YEARS else pd.Series(dtype=float)
    if not roll_f.empty:
        out["rolling_3y"] = {
            "median": float(roll_f.median()), "worst": float(roll_f.min()), "best": float(roll_f.max()),
        }

    tail3 = fund[fund.index >= fund.index[-1] - pd.DateOffset(years=3)]
    plain3 = pd.Series(tail3.values)
    out["risk"] = {
        "volatility_3y": annualized_volatility(plain3),
        "max_drawdown_3y": max_drawdown(plain3)[0] if len(plain3) > 2 else None,
        "sharpe_3y": sharpe_ratio(plain3),
    }

    checks: List[Dict[str, Any]] = out["checks"]

    def add(key: str, ok: Optional[bool], title: str, detail: str) -> None:
        checks.append({"key": key, "ok": ok, "title": title, "detail": detail})

    # --- track record -------------------------------------------------------------------------
    add(
        "history", age >= MIN_HISTORY_YEARS, "Track record",
        f"{age:.1f} years of history" + ("" if age >= MIN_HISTORY_YEARS else " (under 3, too early to judge)"),
    )

    # --- cost and plan ------------------------------------------------------------------------
    d_ter = ter.get("direct_ter") if ter else None
    r_ter = ter.get("regular_ter") if ter else None
    limit = INDEX_TER_MAX if kind == "index" else ACTIVE_TER_MAX
    # judge the plan you would actually pay for
    paid_ter, paid_label = (r_ter, "Regular") if plan == "Regular" else (d_ter, "Direct")
    if paid_ter is not None:
        add("cost", paid_ter <= limit, "Cost",
            f"{paid_ter:.2f}% a year in the {paid_label} plan "
            + (f"(comfortable under {limit:g}%)" if paid_ter <= limit else f"(higher than the {limit:g}% to aim for)"))
    else:
        add("cost", None, "Cost", "expense ratio not found")
    out["cost"] = {"direct_ter": d_ter, "regular_ter": r_ter}
    if plan == "Regular":
        extra = ""
        saving = None
        if d_ter is not None and r_ter is not None and r_ter > d_ter:
            gap = r_ter - d_ter
            extra = f": about {gap:.2f}% a year more than Direct ({d_ter:.2f}%)"
            if holding_value:
                saving = holding_value * gap / 100
                extra += f", ≈ ₹{saving:,.0f} a year on your holding"
            else:
                extra += f", ≈ ₹{1_00_000 * gap / 100:,.0f} a year on every ₹1 lakh"
        add("plan", False, "Plan", "this is the Regular plan, which pays the distributor a commission" + extra)
        out["cost"]["annual_saving_inr"] = saving
    elif plan == "Direct":
        add("plan", True, "Plan", "Direct plan (no distributor commission)")

    # --- performance vs the benchmark ---------------------------------------------------------
    have_bench = b_series is not None and not b_series.empty
    if kind == "active_equity" and have_bench:
        horizon = "5Y" if out["returns"]["5Y"] is not None and out["bench_returns"].get("5Y") is not None else "3Y"
        f_ret, b_ret = out["returns"].get(horizon), out["bench_returns"].get(horizon)
        if f_ret is not None and b_ret is not None:
            add("alpha", f_ret > b_ret, "Beats its benchmark",
                f"{_fmt(f_ret)} a year vs {out['benchmark']} {_fmt(b_ret)} over {horizon[0]} years "
                f"({f_ret - b_ret:+.1f}%)")
        else:
            add("alpha", None, "Beats its benchmark", "not enough history to compare")

        if not roll_f.empty:
            roll_b = _rolling_3y(b_series)
            both = pd.concat([roll_f, roll_b.reindex(roll_f.index, method="ffill")], axis=1).dropna()
            if len(both) > 60:
                share = float((both.iloc[:, 0] > both.iloc[:, 1]).mean() * 100.0)
                out["rolling_3y"]["beat_pct"] = share
                add("consistency", share >= BEAT_SHARE_MIN, "Consistent, not lucky",
                    f"beat {out['benchmark']} in {share:.0f}% of all 3-year periods (aim for {BEAT_SHARE_MIN:.0f}%+)")
            else:
                add("consistency", None, "Consistent, not lucky", "not enough overlapping history")
        else:
            add("consistency", None, "Consistent, not lucky", "needs 3+ years of history")

        b3 = b_series[b_series.index >= b_series.index[-1] - pd.DateOffset(years=3)]
        b_sharpe = sharpe_ratio(pd.Series(b3.values))
        f_sharpe = out["risk"]["sharpe_3y"]
        out["risk"]["bench_sharpe_3y"] = b_sharpe
        if f_sharpe is not None and b_sharpe is not None:
            add("risk_adjusted", f_sharpe >= b_sharpe, "Return for the risk taken",
                f"Sharpe {f_sharpe:.2f} vs {out['benchmark']} {b_sharpe:.2f} (higher = more return per unit of risk)")
        else:
            add("risk_adjusted", None, "Return for the risk taken", "not enough history")

        dc = _downside_capture(fund, b_series)
        out["risk"]["downside_capture"] = dc
        if dc is not None:
            add("downside", dc < 100.0, "Holds up in falling months",
                f"in months the market fell, this fund fell {dc:.0f}% as much (under 100% is better)")
        else:
            add("downside", None, "Holds up in falling months", "not enough falling months to measure")

    elif kind == "index" and have_bench:
        f3, b3r = out["returns"].get("3Y"), out["bench_returns"].get("3Y")
        if f3 is not None and b3r is not None:
            gap = f3 - b3r
            add("tracking", abs(gap) <= TRACKING_MAX, "Tracks its index",
                f"{_fmt(f3)} a year vs {out['benchmark']} {_fmt(b3r)} over 3 years ({gap:+.1f}%; "
                f"within {TRACKING_MAX:g}% is fine)")
        else:
            add("tracking", None, "Tracks its index", "not enough history to compare")
    elif kind in ("active_equity", "index"):
        add("alpha", None, "Beats its benchmark", "couldn't load benchmark data right now")

    # --- verdict ------------------------------------------------------------------------------
    scored = [c for c in checks if c["ok"] is not None]
    passed = sum(1 for c in scored if c["ok"])
    out["passed"], out["total"] = passed, len(scored)
    if kind == "other":
        out["passed"] = out["total"] = 0
    out["verdict"], out["verdict_reason"] = verdict_from_checks(kind, plan, age, checks)
    return out


LEVELS = ["Weak, worth reviewing", "Average", "Good", "Strong"]


def verdict_from_checks(kind: str, plan: Optional[str], age: float, checks: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Turn the checks into a headline. Quality is judged on *performance*, never on easy checks like
    having a long history; cost still matters (hugely for index funds), but holding the Regular plan is
    flagged as an action in its own check rather than counted against the fund."""
    if kind == "other":
        return "Scorecard is built for plain Indian equity funds; only cost and plan are checked here.", ""
    if age < MIN_HISTORY_YEARS:
        return "Too new to judge", ""
    perf_keys = {"alpha", "consistency", "risk_adjusted", "downside"} if kind == "active_equity" else {"tracking"}
    perf = [c for c in checks if c["key"] in perf_keys and c["ok"] is not None]
    if len(perf) < (3 if kind == "active_equity" else 1):
        return "Not enough data to judge performance", ""
    ok = {c["key"]: c["ok"] for c in checks}
    share = sum(1 for c in perf if c["ok"]) / len(perf)
    level = 3 if share >= 0.75 else 2 if share >= 0.5 else 1 if share >= 0.25 else 0
    reason = ""
    if kind == "active_equity" and ok.get("alpha") is False:
        if level > 1:
            reason = "It trails its benchmark over the long run, which caps the rating."
        level = min(level, 1)
    if ok.get("cost") is False and plan != "Regular":
        level = max(0, level - 1)
        reason = reason or "Its expense ratio is high, which lowers the rating."
    return LEVELS[level], reason
