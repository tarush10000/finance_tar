"""Monthly investment plan: how much you intend to put into each part of your portfolio every month.

The plan is a fixed budget split into buckets. Each month the advisor may tilt the equity and gold buckets a little
(using the same rules as the per-SIP advisor), but the TOTAL NEVER CHANGES: whatever the tilts add or remove is
absorbed by the debt bucket (or, if you have no debt bucket, by your biggest bucket). If debt can't absorb it all,
the tilts are scaled back so the total still comes out exactly the same.
"""

from typing import Dict, Optional

# key -> label, in the order shown to the user
BUCKETS: Dict[str, str] = {
    "large": "Nifty 50 / large cap",
    "flexi": "Flexi cap",
    "mid": "Midcap",
    "small": "Smallcap",
    "debt": "Debt",
    "gold": "Gold",
}

# ₹25,000 a month. Used when the user skips setting up their own plan.
DEFAULT_PLAN: Dict[str, float] = {
    "large": 10500.0, "flexi": 5500.0, "mid": 0.0, "small": 1500.0, "debt": 5000.0, "gold": 2500.0,
}

# which index's valuation says whether a bucket is cheap (gold and debt have no valuation)
BUCKET_VALUATION_KEY = {"large": "nifty50", "flexi": "nifty500", "mid": "midcap150", "small": "smallcap250"}

# valuation_key_for() in advisor_service returns these; map to the bucket they belong in
VALUATION_KEY_BUCKET = {
    "nifty50": "large", "next50": "large", "nifty500": "flexi", "midcap150": "mid", "smallcap250": "small",
}

MAX_BUCKET_AMOUNT = 10_000_000.0
STEP = 100.0
MIN_CHANGE_PCT = 10.0


def plan_total(plan: Dict[str, float]) -> float:
    return sum(plan.get(k, 0.0) for k in BUCKETS)


def clean_plan(raw: Optional[Dict[str, float]]) -> Dict[str, float]:
    """Keep only known buckets, as non-negative numbers; anything missing becomes 0."""
    raw = raw or {}
    out: Dict[str, float] = {}
    for key in BUCKETS:
        try:
            out[key] = max(0.0, float(raw.get(key, 0.0) or 0.0))
        except (TypeError, ValueError):
            out[key] = 0.0
    return out


def parse_amount(text: str) -> Optional[float]:
    """'₹10,500' / '10500' / '10.5k' / '0' -> a rupee amount, or None if it isn't one."""
    t = text.strip().lower().replace("₹", "").replace("rs.", "").replace("rs", "").replace(",", "").replace(" ", "")
    mult = 1.0
    if t.endswith("k"):
        mult, t = 1000.0, t[:-1]
    elif t.endswith("lakh"):
        mult, t = 100000.0, t[:-4]
    elif t.endswith("l"):
        mult, t = 100000.0, t[:-1]
    try:
        value = float(t) * mult
    except ValueError:
        return None
    if value != value or value < 0 or value > MAX_BUCKET_AMOUNT:  # NaN, negative, absurd
        return None
    return round(value)


def _round_step(x: float) -> float:
    return int(x / STEP + 0.5) * STEP


def rebalance(base: Dict[str, float], desired: Dict[str, float], flex: float) -> Dict[str, float]:
    """Turn the buckets' wished-for amounts into amounts that add up to exactly the same total as `base`.

    `desired` holds what each non-debt bucket would like (from the advisor rules). Debt absorbs the difference: it can
    take on up to 2x flex of itself (at most +100%), but is only ever cut by your flex (50% by default), so a debt
    part you've planned never disappears. If it can't absorb it all, the tilts are scaled back. Changes under 10% are ignored, and amounts move in ₹100 steps. Returns a full {bucket: amount}.
    """
    total = sum(base.values())
    funded = [k for k, v in base.items() if v > 0]
    if not funded or flex <= 0:
        return dict(base)

    absorber = "debt" if base.get("debt", 0) > 0 else max(funded, key=lambda k: base[k])
    room_up = base[absorber] * (min(1.0, flex * 2) if absorber == "debt" else flex)
    room_down = base[absorber] * flex
    others = [k for k in funded if k != absorber]

    deltas = {k: desired.get(k, base[k]) - base[k] for k in others}
    net = sum(deltas.values())
    absorbed = max(-room_down, min(room_up, -net))  # what the absorber can actually take on (negative = gives up)
    residual = net + absorbed               # > 0: others add more than can be funded; < 0: others free up too much
    if residual > 1e-9:
        pos = sum(d for d in deltas.values() if d > 0)
        scale = max(0.0, (pos - residual) / pos) if pos else 0.0
        deltas = {k: d * scale if d > 0 else d for k, d in deltas.items()}
    elif residual < -1e-9:
        neg = -sum(d for d in deltas.values() if d < 0)
        scale = max(0.0, (neg + residual) / neg) if neg else 0.0
        deltas = {k: d * scale if d < 0 else d for k, d in deltas.items()}

    out = dict(base)
    for k in others:
        if abs(deltas[k]) < 1e-9:
            continue
        new = max(0.0, _round_step(base[k] + deltas[k]))
        if base[k] > 0 and abs(new - base[k]) / base[k] * 100.0 < MIN_CHANGE_PCT:
            new = base[k]  # too small to bother with
        out[k] = new
    out[absorber] = total - sum(v for k, v in out.items() if k != absorber)

    # rounding can overshoot a little: if the absorber would go negative, undo the biggest increase one step at a time
    while out[absorber] < 0:
        grown = [k for k in others if out[k] > base[k]]
        if not grown:
            return dict(base)
        top = max(grown, key=lambda k: out[k] - base[k])
        out[top] -= STEP
        out[absorber] += STEP
    return out


# ---------------------------------------------------------------------------------------------- one-line reasons
# The plan screen shows one short, plain sentence per part (the detailed signals stay available in the data).

def equity_reason(valuation: Optional[Dict], near_high: bool, tilts_on: bool = True) -> str:
    from backend.app.analysis.sip_advisor import valuation_effect

    if not tilts_on:
        return "Tilts are off, so this is just your plan."
    if not valuation:
        return "No market data right now, so no change."
    pe, pct = valuation["pe"], valuation["percentile"]
    if pct is None:
        return f"Still building price history (P/E {pe:.0f}), so no change."
    effect, _ = valuation_effect(pct)
    if effect > 0 and near_high:
        return f"Looks cheap (P/E {pe:.0f}), but the market is at its high, so no extra this month."
    if effect > 0:
        return f"Looks cheap (P/E {pe:.0f}), so a bit more this month."
    if effect < 0:
        return f"Looks expensive (P/E {pe:.0f}), so a bit less this month."
    return f"Fairly priced (P/E {pe:.0f}), so no change."


def gold_reason(range_pos: Optional[float], overweight: bool, diff: float, tilts_on: bool = True) -> str:
    if not tilts_on:
        return "Tilts are off, so this is just your plan."
    if range_pos is None:
        return "Can't read gold's price right now, so no change."
    if diff > 0 and range_pos <= 0.2:
        return "Gold is near its 52-week low, so a bit more this month."
    if diff > 0:
        return "You hold less gold than planned, so a bit more this month."
    if diff < 0:
        return "You hold more gold than planned and the price is high, so a bit less."
    if overweight:
        return "You hold plenty of gold, but the price isn't high, so no change."
    return "No change this month."


def debt_reason(diff: float, total: float) -> str:
    if diff:
        return f"Takes up the difference so your total stays ₹{total:,.0f}."
    return "The steady part of your plan."
