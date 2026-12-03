"""Debt fund shortlist rules. Pure functions over a fund's NAV history (see services/debt_screener_service.py).

Debt funds can't be judged by "did it beat an index". What matters is that the fund quietly earns its interest and
never has a bad day (a bad day in a debt fund usually means a borrower defaulted or interest rates jumped). So within
each low-risk category we:
  1. drop funds that are closed/stale, younger than 3 years, or that ever fell more than the category normally would;
  2. rank what's left by their 3-year return a year.
"""

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

HISTORY_YEARS = 3
MAX_STALE_DAYS = 7
MIN_HISTORY_DAYS = int(HISTORY_YEARS * 365.25) - 20

# AMFI/MFapi category -> (short key, title, one-line purpose, worst fall (%) we tolerate in 3 years)
KINDS: Dict[str, Dict[str, Any]] = {
    "liquid": {"category": "Debt Scheme - Liquid Fund", "title": "Liquid",
               "blurb": "for money you may need within months", "words": ("liquid",), "max_fall": 0.3},
    "money": {"category": "Debt Scheme - Money Market Fund", "title": "Money market",
              "blurb": "for money you may need within a year", "words": ("money market",), "max_fall": 0.5},
    "short": {"category": "Debt Scheme - Short Duration Fund", "title": "Short duration",
              "blurb": "for money you can leave for 2 to 3 years", "words": ("short duration", "short term"),
              "max_fall": 1.5},
}
CATEGORY_TO_KIND = {v["category"]: k for k, v in KINDS.items()}

EXCLUDED_WORDS = ("etf", "segregated", "fmp", "fixed maturity", "interval", "idcw", "dividend", "regular", "bonus")
PICKS_PER_KIND = 2


def parse_date(text: str) -> Optional[date]:
    try:
        return datetime.strptime(text, "%d-%m-%Y").date()
    except (TypeError, ValueError):
        return None


def is_direct_growth(name: str) -> bool:
    lower = name.lower()
    return "direct" in lower and "growth" in lower and not any(w in lower for w in EXCLUDED_WORDS)


def analyse_nav(rows: List[Dict[str, Any]], today: date) -> Optional[Dict[str, Any]]:
    """MFapi NAV rows ({'date': 'dd-mm-yyyy', 'nav': '12.3'}) -> 1y and 3y return and the worst fall, or None if the
    fund is stale or doesn't have three years of history."""
    pts = []
    for r in rows:
        d, nav = parse_date(r.get("date")), r.get("nav")
        try:
            nav = float(nav)
        except (TypeError, ValueError):
            continue
        if d and nav > 0:
            pts.append((d, nav))
    pts.sort()
    if len(pts) < 100:
        return None
    first_d, first_nav = pts[0]
    last_d, last_nav = pts[-1]
    if (today - last_d).days > MAX_STALE_DAYS or (last_d - first_d).days < MIN_HISTORY_DAYS:
        return None

    years = (last_d - first_d).days / 365.25
    cagr3 = ((last_nav / first_nav) ** (1 / years) - 1) * 100.0

    cutoff = last_d - timedelta(days=365)
    year_ago = [p for p in pts if p[0] <= cutoff]
    cagr1 = ((last_nav / year_ago[-1][1]) - 1) * 100.0 if year_ago else None

    peak, worst = pts[0][1], 0.0
    for _, nav in pts:
        peak = max(peak, nav)
        worst = max(worst, (peak - nav) / peak * 100.0)
    return {"cagr3": cagr3, "cagr1": cagr1, "max_fall": worst, "last_date": last_d.isoformat()}


def rank_kind(kind: str, funds: List[Dict[str, Any]], top: int = PICKS_PER_KIND) -> List[Dict[str, Any]]:
    """funds: [{'name', 'cagr1', 'cagr3', 'max_fall', ...}] already analysed, all in this category."""
    limit = KINDS[kind]["max_fall"]
    ok = [f for f in funds if f["max_fall"] <= limit and f.get("cagr3") is not None]
    ok.sort(key=lambda f: (-f["cagr3"], f["max_fall"]))
    return ok[:top]


def build_result(by_kind: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    kinds = []
    for key, spec in KINDS.items():
        funds = by_kind.get(key, [])
        kinds.append({"key": key, "title": spec["title"], "blurb": spec["blurb"], "checked": len(funds),
                      "picks": rank_kind(key, funds)})
    return {"mode": "debt", "key": "debt", "title": "Debt funds", "kinds": kinds,
            "empty": not any(k["picks"] for k in kinds)}
