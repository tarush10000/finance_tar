"""Fund screener rules. Pure functions over AMFI performance rows (see data_sources/amfi_performance.py).

Active funds are judged against their own official benchmark's total return, over several horizons, and need to
have earned that edge consistently (information ratio). Index funds and gold ETFs are all trying to do the same
thing, so they are ranked by how closely they deliver the benchmark after costs: the gap is, in effect, their
cost plus tracking error.
"""

from typing import Any, Dict, List, Optional

MIN_AUM_CR = 500.0       # skip tiny funds: they can close or merge
MIN_AUM_CR_GOLD = 300.0
IR_MIN = 0.3             # information ratio: alpha per unit of extra risk; above ~0.3 means a steady edge

# key -> (title, AMFI category id, AMFI sub-category id, mode, benchmark label (index mode only))
SCREENS: Dict[str, Dict[str, Any]] = {
    "large": {"title": "Large cap", "cat": 1, "sub": 1, "mode": "active"},
    "flexi": {"title": "Flexi cap", "cat": 1, "sub": 3, "mode": "active"},
    "mid": {"title": "Mid cap", "cat": 1, "sub": 5, "mode": "active"},
    "small": {"title": "Small cap", "cat": 1, "sub": 6, "mode": "active"},
    "elss": {"title": "ELSS (tax saving)", "cat": 1, "sub": 8, "mode": "active"},
    "nifty50": {"title": "Nifty 50 index funds", "cat": 5, "sub": 38, "mode": "index", "benchmark": "Nifty 50 TRI",
                "single_plan": False},  # funds with a Direct plan: the kind you can run a monthly SIP in
    "next50": {"title": "Nifty Next 50 index funds", "cat": 5, "sub": 38, "mode": "index",
               "benchmark": "Nifty Next 50 TRI", "single_plan": False},
    "gold": {"title": "Gold ETFs", "cat": 5, "sub": 38, "mode": "index", "benchmark": "Gold Index",
             "name_contains": "gold", "min_aum": MIN_AUM_CR_GOLD, "single_plan": True},
    # debt funds are ranked by services/debt_screener_service.py from MFapi NAV history, not AMFI's feed
    "debt": {"title": "Debt funds", "mode": "debt"},
}


def _gap(fund: Optional[float], bench: Optional[float]) -> Optional[float]:
    return None if fund is None or bench is None else fund - bench


def _fmt(v: Optional[float]) -> str:
    return "n/a" if v is None else f"{v:.1f}%"


def screen_active(rows: List[Dict[str, Any]], min_aum: float = MIN_AUM_CR, top: int = 3) -> Dict[str, Any]:
    """Rank active funds on how consistently they beat their benchmark."""
    rows = [r for r in rows if not r.get("single_plan")]  # active funds are judged on their Direct plan
    universe = len(rows)
    eligible = [r for r in rows if r.get("r5") is not None and (r.get("aum") or 0) >= min_aum]
    beat5 = sum(1 for r in eligible if (_gap(r["r5"], r.get("b5")) or -1) > 0)
    scored = []
    for r in eligible:
        checks = {
            "3Y": _gap(r.get("r3"), r.get("b3")),
            "5Y": _gap(r.get("r5"), r.get("b5")),
            "10Y": _gap(r.get("r10"), r.get("b10")),
        }
        known = {k: v for k, v in checks.items() if v is not None}
        passed = sum(1 for v in known.values() if v > 0)
        ir_ok = r.get("ir5") is not None and r["ir5"] >= IR_MIN
        total = len(known) + (1 if r.get("ir5") is not None else 0)
        score = passed + (1 if ir_ok else 0)
        if not known.get("5Y", -1) > 0:
            continue  # must beat its benchmark over 5 years to be shortlisted at all
        scored.append({
            "name": r["name"], "aum": r.get("aum"), "benchmark": r.get("benchmark"),
            "r1": r.get("r1"), "r3": r.get("r3"), "r5": r.get("r5"), "r10": r.get("r10"),
            "gaps": checks, "ir5": r.get("ir5"), "passed": score, "of": total,
            "summary": f"beat {r.get('benchmark')} in {passed} of {len(known)} periods"
                       + (f", steady edge (information ratio {r['ir5']:.2f})" if ir_ok else ""),
        })
    scored.sort(key=lambda x: (-x["passed"], -(x["gaps"]["5Y"] or 0), -(x["aum"] or 0)))
    return {
        "mode": "active", "universe": universe, "eligible": len(eligible), "beat_5y": beat5,
        "picks": scored[:top], "min_aum": min_aum,
    }


def screen_index(rows: List[Dict[str, Any]], benchmark: str, min_aum: float = MIN_AUM_CR, top: int = 3,
                 name_contains: Optional[str] = None, single_plan: Optional[bool] = None) -> Dict[str, Any]:
    """Rank index funds/ETFs by 5-year gap to the index (cost + tracking error); bigger = better."""
    pool = [
        r for r in rows
        if r.get("benchmark") == benchmark
        and (not name_contains or name_contains in r["name"].lower())
        and (single_plan is None or bool(r.get("single_plan")) == single_plan)
    ]
    eligible = [r for r in pool if (r.get("aum") or 0) >= min_aum and r.get("r5") is not None and r.get("b5") is not None]
    scored = []
    for r in eligible:
        gap5 = r["r5"] - r["b5"]
        scored.append({
            "name": r["name"], "aum": r.get("aum"), "benchmark": benchmark,
            "r1": r.get("r1"), "r3": r.get("r3"), "r5": r["r5"], "r10": r.get("r10"),
            "gaps": {"3Y": _gap(r.get("r3"), r.get("b3")), "5Y": gap5, "10Y": _gap(r.get("r10"), r.get("b10"))},
            "ir5": None, "passed": 0, "of": 0,
            "summary": f"{abs(gap5):.2f}% a year {'behind' if gap5 < 0 else 'ahead of'} the index after costs",
        })
    scored.sort(key=lambda x: (-x["gaps"]["5Y"], -(x["aum"] or 0)))
    spread = (scored[0]["gaps"]["5Y"] - scored[-1]["gaps"]["5Y"]) if scored else 0.0
    return {
        "mode": "index", "universe": len(pool), "eligible": len(eligible), "picks": scored[:top],
        "spread": spread, "min_aum": min_aum, "benchmark": benchmark,
    }


def run_screen(key: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    spec = SCREENS[key]
    if spec["mode"] == "active":
        out = screen_active(rows, spec.get("min_aum", MIN_AUM_CR))
    else:
        out = screen_index(rows, spec["benchmark"], spec.get("min_aum", MIN_AUM_CR),
                           name_contains=spec.get("name_contains"), single_plan=spec.get("single_plan"))
    out["key"], out["title"] = key, spec["title"]
    return out
