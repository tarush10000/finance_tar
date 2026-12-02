"""SIP advisor rules: how much should this month's SIP be, given where the market is?

Design goals, in order: never stop your habit, stay inside limits you chose, and explain every nudge.

* The suggestion is always `base amount x multiplier`, never compounding on the previous suggestion.
* The multiplier is bounded by your flex setting (default +/-50%, i.e. 0.5x to 1.5x) and moves in 0.25 steps.
* Equity SIPs use two signals: valuation (the index's P/E percentile against its own history) and how far the
  index has fallen from its 52-week high. Cheap and fallen => more; expensive => less.
* When the index is right at its 52-week high, an increase is held back by one step (cheap earnings-wise, but you'd be
  buying at the top of the price range). It never turns a buy into a sell.
* Gold has no P/E, so its signal is drift from your allocation target, checked against its price: it is only trimmed
  when its price is high in its 52-week range; near the bottom of the range it leans towards buying instead.
* Debt/liquid and overseas funds are not adjusted.
* Changes smaller than 10% are ignored (noise), and a fund rated "Weak" is never topped up, however cheap the market.

Timing the market adds little over decades; the point of the bounded range is a gentle tilt, not a trade.
"""

from typing import Any, Dict, List, Optional

STEP = 0.25
MIN_CHANGE_PCT = 10.0
MIN_SIP_AMOUNT = 500.0
NEAR_HIGH_PCT = 3.0   # index within this % of its 52-week high counts as "at its high"
GOLD_LOW_RANGE = 0.20   # gold in the bottom fifth of its 52-week range
GOLD_HIGH_RANGE = 0.80  # gold in the top fifth of its 52-week range

# (upper percentile bound, effect on multiplier, label)
VALUATION_BANDS = [
    (15.0, +0.50, "cheap"),
    (30.0, +0.25, "on the cheaper side"),
    (70.0, 0.00, "fairly valued"),
    (85.0, -0.25, "on the expensive side"),
    (101.0, -0.50, "expensive"),
]


def _ordinal(n: float) -> str:
    n = int(round(n))
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def valuation_effect(pct: Optional[float]) -> Optional[tuple]:
    if pct is None:
        return None
    for upper, effect, label in VALUATION_BANDS:
        if pct < upper:
            return effect, label
    return VALUATION_BANDS[-1][1], VALUATION_BANDS[-1][2]


def dip_effect(drawdown_pct: Optional[float]) -> tuple:
    """Extra push when the index is well off its high. Falls are when SIPs buy the most for the money."""
    if drawdown_pct is None:
        return 0.0, "unknown"
    if drawdown_pct >= 20:
        return 0.25, "in a deep fall"
    if drawdown_pct >= 10:
        return 0.10, "in a correction"
    if drawdown_pct >= 5:
        return 0.0, "slightly off its high"
    return 0.0, "near its high"


def round_step(x: float) -> float:
    return int(x / STEP + 0.5 if x >= 0 else x / STEP - 0.5) * STEP  # half away from zero (not banker's rounding)


def round_amount(x: float, base: float) -> float:
    """Round to a sensible SIP amount (nearest 100 under 5,000; 250 up to 20,000; 500 above) so that a 1.25x tilt
    stays about 1.25x instead of being rounded away; never below Coin's minimum."""
    step = 100.0 if base < 5000 else 250.0 if base < 20000 else 500.0
    amt = int(x / step + 0.5) * step  # half up
    return max(amt, min(base, MIN_SIP_AMOUNT))


def _decide(base: float, current: float, multiplier: float) -> Dict[str, Any]:
    suggested = round_amount(base * multiplier, base)
    change_pct = (suggested - current) / current * 100.0 if current > 0 else 0.0
    if abs(change_pct) < MIN_CHANGE_PCT or suggested == current:
        return {"action": "keep", "suggested": current, "change_pct": 0.0}
    return {"action": "increase" if suggested > current else "decrease", "suggested": suggested, "change_pct": change_pct}


def advise_equity(
    base: float,
    current: float,
    valuation: Optional[Dict[str, Any]],
    drawdown_pct: Optional[float],
    flex: float = 0.5,
    quality: Optional[str] = None,
) -> Dict[str, Any]:
    """valuation: ValuationService.snapshot() output (or None); flex: 0.5 means +/-50%."""
    signals: List[Dict[str, Any]] = []
    total = 0.0
    val = valuation_effect(valuation.get("percentile")) if valuation else None
    if val:
        effect, label = val
        total += effect
        years = valuation["samples"] // 12
        pct = valuation["percentile"]
        if effect == 0.0:
            where = (f"{valuation['label']} P/E {valuation['pe']:.1f} is near the middle of its range over the last {years} years "
                     f"({_ordinal(pct)} percentile), so it looks {label}")
        elif pct < 50:
            where = (f"{valuation['label']} P/E {valuation['pe']:.1f} is cheaper than {100 - pct:.0f}% of the last {years} years, "
                     f"so it looks {label}")
        else:
            where = (f"{valuation['label']} P/E {valuation['pe']:.1f} is dearer than {pct:.0f}% of the last {years} years, "
                     f"so it looks {label}")
        signals.append({"name": "Valuation", "effect": effect, "text": where})
    elif valuation:
        signals.append({"name": "Valuation", "effect": 0.0,
                        "text": f"{valuation['label']} P/E {valuation['pe']:.1f}; not enough history yet to rank it"})
    else:
        signals.append({"name": "Valuation", "effect": 0.0, "text": "valuation data unavailable right now"})

    d_effect, d_label = dip_effect(drawdown_pct)
    total += d_effect
    if drawdown_pct is not None:
        signals.append({"name": "Fall from high", "effect": d_effect,
                        "text": f"the index is {drawdown_pct:.1f}% below its 52-week high ({d_label})"})
    if val is None:
        total *= 0.5  # only one weak signal: half-strength
    if drawdown_pct is not None and drawdown_pct < NEAR_HIGH_PCT and total > 0:
        brake = -min(STEP, total)  # hold back one step, but never turn a buy into a sell
        total += brake
        signals.append({"name": "At its high", "effect": brake,
                        "text": "the index is at its 52-week high, so I'm holding back one step of the increase"})

    multiplier = round_step(max(-flex, min(flex, total)))
    note = ""
    if quality and quality.startswith("Weak") and multiplier > 0:
        multiplier = 0.0
        note = "This fund is rated Weak on /fund, so I wouldn't add to it even though the market looks cheap. Review it first."
    result = {"multiplier": 1.0 + multiplier, "signals": signals, "note": note, "kind": "equity"}
    result.update(_decide(base, current, 1.0 + multiplier))
    return result


def advise_gold(
    base: float,
    current: float,
    gold_weight_pct: float,
    target_pct: float,
    below_200dma: Optional[bool] = None,
    flex: float = 0.5,
    range_pos: Optional[float] = None,
) -> Dict[str, Any]:
    """range_pos: where gold's price sits in its 52-week range, 0 = at the low, 1 = at the high (None = unknown)."""
    gap = target_pct - gold_weight_pct
    if gap >= 8:
        total = 0.5
    elif gap >= 3:
        total = 0.25
    elif gap <= -8:
        total = -0.5
    elif gap <= -3:
        total = -0.25
    else:
        total = 0.0
    signals = [{
        "name": "Allocation", "effect": total,
        "text": f"gold is {gold_weight_pct:.1f}% of your portfolio against a {target_pct:g}% target"
                + (" (on target)" if total == 0 else " (below target)" if total > 0 else " (above target)"),
    }]

    # price check: only sell when the price is high; when it is low, lean towards buying
    if range_pos is None:
        if total < 0:
            total = 0.0
            signals.append({"name": "Price", "effect": 0.0,
                            "text": "I couldn't read gold's price range, so I won't suggest selling right now"})
    elif range_pos <= GOLD_LOW_RANGE:
        was_trim = total < 0
        total = max(total, 0.0) + STEP
        signals.append({"name": "Price", "effect": STEP,
                        "text": "gold is near the bottom of its 52-week price range, so I lean towards buying"
                                + (" (you're above your allocation target, so I'm only pausing the trim here)" if was_trim else "")})
    elif range_pos < GOLD_HIGH_RANGE:
        if total < 0:
            total = 0.0
            signals.append({"name": "Price", "effect": 0.0,
                            "text": "gold is above your target but its price isn't high, so I won't suggest selling just to rebalance"})
    else:
        if total < 0:
            signals.append({"name": "Price", "effect": 0.0, "text": "gold is near its 52-week high, a fair time to trim"})
        elif total > 0:
            total = max(0.0, total - STEP)
            signals.append({"name": "Price", "effect": -STEP,
                            "text": "gold is near its 52-week high, so I'm adding a step less"})

    if below_200dma is not None and total > 0:
        signals.append({"name": "Price", "effect": 0.0,
                        "text": "gold is below its 200-day average, a fair time to add" if below_200dma
                        else "gold is above its 200-day average; fine to add gradually rather than all at once"})
    multiplier = round_step(max(-flex, min(flex, total)))
    result = {"multiplier": 1.0 + multiplier, "signals": signals, "note": "", "kind": "gold"}
    result.update(_decide(base, current, 1.0 + multiplier))
    return result


def advise_unadjusted(reason: str, current: float) -> Dict[str, Any]:
    return {"multiplier": 1.0, "signals": [{"name": "Not adjusted", "effect": 0.0, "text": reason}], "note": "",
            "kind": "fixed", "action": "keep", "suggested": current, "change_pct": 0.0}


def asset_mix(values: Dict[str, float]) -> Dict[str, float]:
    """{'equity': ₹, 'gold': ₹, 'other': ₹} -> percentages."""
    total = sum(values.values())
    return {k: (v / total * 100.0 if total > 0 else 0.0) for k, v in values.items()}


def mix_note(weights: Dict[str, float], gold_target: float) -> Optional[str]:
    gold = weights.get("gold", 0.0)
    gap = gold_target - gold
    if gap >= 3:
        return (f"Gold is {gold:.1f}% of your money against a {gold_target:g}% target. "
                "Your next top-up could go to a gold ETF or fund (see /find, Gold).")
    if gap <= -3:
        return f"Gold is {gold:.1f}%, above your {gold_target:g}% target. Hold off adding more for now."
    return None
