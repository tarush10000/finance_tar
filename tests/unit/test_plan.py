"""Monthly plan: parsing amounts and keeping the total fixed while tilting buckets (offline, deterministic)."""

import pytest

from backend.app.analysis.plan import DEFAULT_PLAN, clean_plan, parse_amount, plan_total, rebalance


def test_default_plan_is_25000_and_clean_plan_fills_gaps():
    assert plan_total(DEFAULT_PLAN) == 25000.0
    cleaned = clean_plan({"large": "1000", "bogus": 5, "gold": -20, "debt": None})
    assert cleaned["large"] == 1000.0 and cleaned["gold"] == 0.0 and cleaned["debt"] == 0.0 and "bogus" not in cleaned
    assert set(clean_plan(None)) == set(DEFAULT_PLAN)


@pytest.mark.parametrize("text,expected", [
    ("10500", 10500), ("₹10,500", 10500), ("10k", 10000), ("1.5k", 1500), ("2l", 200000), ("0", 0), (" 2500 ", 2500),
])
def test_parse_amount_accepts_common_ways_of_typing_money(text, expected):
    assert parse_amount(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "-5", "nan", "inf", "99999999999", "1,2,x"])
def test_parse_amount_rejects_junk(text):
    assert parse_amount(text) is None


def test_rebalance_keeps_total_exactly_and_debt_absorbs():
    base = dict(DEFAULT_PLAN)
    desired = dict(base, large=12100.0, flexi=6400.0, gold=1300.0)  # +1600 +900 -1200 = +1300 wanted
    out = rebalance(base, desired, 0.5)
    assert sum(out.values()) == pytest.approx(sum(base.values()))
    assert out["large"] == 12100.0 and out["flexi"] == 6400.0 and out["gold"] == 1300.0
    assert out["debt"] == 5000.0 - 1300.0


def test_rebalance_scales_tilts_back_when_debt_cannot_absorb_everything():
    base = {"large": 10000.0, "flexi": 0.0, "mid": 0.0, "small": 0.0, "debt": 4000.0, "gold": 0.0}
    out = rebalance(base, dict(base, large=20000.0), 0.5)  # wants +10,000 but debt may only be cut by 50% (2,000)
    assert sum(out.values()) == pytest.approx(14000.0)
    assert out["debt"] == 2000.0 and out["large"] == 12000.0  # a planned debt part never disappears


def test_rebalance_scales_back_when_tilts_free_up_more_than_debt_can_take():
    base = {"large": 10000.0, "flexi": 0.0, "mid": 0.0, "small": 0.0, "debt": 1000.0, "gold": 0.0}
    out = rebalance(base, dict(base, large=5000.0), 0.5)  # frees 5000 but debt can take at most +1000
    assert sum(out.values()) == pytest.approx(11000.0)
    assert out["debt"] == 2000.0 and out["large"] == 9000.0


def test_rebalance_without_a_debt_bucket_uses_the_biggest_bucket_and_keeps_total():
    base = {"large": 10000.0, "flexi": 5000.0, "mid": 0.0, "small": 0.0, "debt": 0.0, "gold": 0.0}
    out = rebalance(base, dict(base, flexi=6500.0), 0.5)
    assert sum(out.values()) == pytest.approx(15000.0)
    assert out["flexi"] == 6500.0 and out["large"] == 8500.0


def test_rebalance_ignores_tilts_under_ten_percent_and_does_nothing_when_off():
    base = dict(DEFAULT_PLAN)
    out = rebalance(base, dict(base, large=11000.0), 0.5)  # +4.8%: not worth acting on
    assert out == base
    assert rebalance(base, dict(base, large=15000.0), 0.0) == base  # suggestions switched off


def test_rebalance_handles_an_empty_plan():
    zero = {k: 0.0 for k in DEFAULT_PLAN}
    assert rebalance(zero, zero, 0.5) == zero


def test_debt_can_take_on_more_than_it_can_give_up():
    base = {"large": 10000.0, "flexi": 0.0, "mid": 0.0, "small": 0.0, "debt": 4000.0, "gold": 0.0}
    up = rebalance(base, dict(base, large=7000.0), 0.5)  # frees 3000: debt may grow by up to 100% (4000)
    assert up["debt"] == 7000.0 and up["large"] == 7000.0
    down = rebalance(base, dict(base, large=14000.0), 0.5)  # wants +4000: debt may only be cut by 50% (2000)
    assert down["debt"] == 2000.0 and down["large"] == 12000.0 and sum(down.values()) == pytest.approx(14000.0)
