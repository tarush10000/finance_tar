"""Stock quality screen: five plain checks on a company's fundamentals.

This produces a *research list*, not buy calls. A stock that passes is a business that looks healthy on paper;
whether its price is attractive is a separate question (the pullback figure is shown for context only).
Fundamentals come from Yahoo Finance and are occasionally stale or missing, so unknowns are shown as unknown,
never as passes.
"""

from typing import Any, Dict, List, Optional

ROE_MIN = 0.15        # return on equity
DEBT_EQUITY_MAX = 100.0  # Yahoo reports this as a percentage, i.e. 100 = debt equal to equity
MARGIN_MIN = 0.10
GROWTH_MIN = 0.10
PE_MAX = 40.0
MIN_PASSES = 4
ROE_RANK_CAP = 0.40
FINANCIAL_SECTORS = ("financial", "bank", "insurance")


def is_financial(f: Dict[str, Any]) -> bool:
    text = f"{f.get('sector') or ''} {f.get('industry') or ''}".lower()
    return any(w in text for w in FINANCIAL_SECTORS)


def stock_checks(f: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each check: {'key','title','ok': True/False/None,'detail'}."""
    def chk(key: str, title: str, value: Optional[float], ok: Optional[bool], detail: str) -> Dict[str, Any]:
        return {"key": key, "title": title, "ok": ok, "detail": detail if value is not None else "not available"}

    roe, margin, growth, pe = f.get("roe"), f.get("margin"), f.get("earnings_growth"), f.get("pe")
    de = f.get("debt_equity")
    out = [
        chk("roe", "Earns well on shareholders' money", roe, None if roe is None else roe >= ROE_MIN,
            f"return on equity {0 if roe is None else roe * 100:.0f}% (aim for {ROE_MIN * 100:.0f}%+)"),
        chk("margin", "Keeps a healthy slice of sales", margin, None if margin is None else margin >= MARGIN_MIN,
            f"profit margin {0 if margin is None else margin * 100:.0f}% (aim for {MARGIN_MIN * 100:.0f}%+)"),
        chk("growth", "Profits are growing", growth, None if growth is None else growth >= GROWTH_MIN,
            f"earnings growth {0 if growth is None else growth * 100:.0f}% (aim for {GROWTH_MIN * 100:.0f}%+)"),
        chk("pe", "Not wildly priced", pe, None if pe is None else (0 < pe <= PE_MAX),
            f"P/E {0 if pe is None else pe:.0f} (under {PE_MAX:.0f})"),
    ]
    if is_financial(f):
        # banks and NBFCs live on borrowed money, so debt/equity says nothing about their health
        out.append({"key": "debt", "title": "Debt under control", "ok": None, "detail": "not meaningful for banks and lenders"})
    else:
        out.append(chk("debt", "Debt under control", de, None if de is None else de <= DEBT_EQUITY_MAX,
                       f"debt is {0 if de is None else de:.0f}% of equity (under {DEBT_EQUITY_MAX:.0f}%)"))
    return out


def score_stock(f: Dict[str, Any]) -> Dict[str, Any]:
    checks = stock_checks(f)
    known = [c for c in checks if c["ok"] is not None]
    passed = sum(1 for c in known if c["ok"])
    price, high = f.get("price"), f.get("high_52w")
    pullback = (high - price) / high * 100.0 if price and high and high > 0 else None
    return {
        "symbol": f["symbol"], "name": f.get("name") or f["symbol"], "sector": f.get("sector"),
        "checks": checks, "passed": passed, "known": len(known), "pullback_pct": pullback,
        "roe": f.get("roe"), "pe": f.get("pe"), "market_cap": f.get("market_cap"),
    }


def rank_stocks(stocks: List[Dict[str, Any]], top: int = 10) -> Dict[str, Any]:
    scored = [score_stock(s) for s in stocks]
    # must pass at least MIN_PASSES checks AND have enough data to judge (never reward missing data)
    shortlisted = [s for s in scored if s["passed"] >= MIN_PASSES and s["known"] >= MIN_PASSES]
    # ROE is capped for ranking: 95% usually means a thin equity base, not a 95%-better business
    shortlisted.sort(key=lambda s: (-s["passed"], -min(s["roe"] or 0, ROE_RANK_CAP), s["pe"] if s["pe"] else 999))
    return {"analysed": len(scored), "passing": len(shortlisted), "picks": shortlisted[:top]}
