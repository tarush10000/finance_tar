"""Phase 3: valuation history, SIP advisor rules, fund screener, stock screen (offline, deterministic)."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Dict, List, Optional

import httpx
import pytest

from backend.app.analysis.fund_screener import SCREENS, run_screen, screen_active, screen_index
from backend.app.analysis.sip_advisor import (
    advise_equity,
    advise_gold,
    advise_unadjusted,
    asset_mix,
    dip_effect,
    mix_note,
    round_amount,
    round_step,
    valuation_effect,
)
from backend.app.analysis.stock_screen import rank_stocks, score_stock, stock_checks
from backend.app.data_sources.amfi_performance import AmfiPerformanceProvider, compact
from backend.app.database.connection import InMemoryDatabase
from backend.app.database.repositories import BotStateRepository, InstrumentRepository
from backend.app.models.schemas import Instrument, InstrumentType, SipFrequency, SipStatus, TransactionType
from backend.app.services.advisor_service import AdvisorService, asset_class, next_sip_date, valuation_key_for
from backend.app.services.portfolio_service import PortfolioService
from backend.app.services.stock_ideas_service import StockIdeasService, parse_universe
from backend.app.services.valuation_service import ValuationService, parse_indices_csv, percentile

# ----------------------------------------------------------------------------------------- valuation

CSV_HEAD = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n"


def csv_for(pe50: float, pe500: float = 22.0) -> str:
    return (CSV_HEAD
            + f"Nifty 50,27-11-2026,1,1,1,25607.2,0,0,1,1,{pe50},3.1,1.3\n"
            + f"Nifty 500,27-11-2026,1,1,1,23949.3,0,0,1,1,{pe500},3.3,1.2\n"
            + "Nifty Bank,27-11-2026,1,1,1,60000,0,0,1,1,15,2.5,1.0\n")


def test_parse_indices_csv_keeps_only_wanted_indices_and_rejects_html():
    parsed = parse_indices_csv(csv_for(20.86))
    assert set(parsed) == {"nifty50", "nifty500"} and parsed["nifty50"]["pe"] == 20.86 and parsed["nifty50"]["dy"] == 1.3
    assert parse_indices_csv("<!DOCTYPE html><html>404</html>") == {}  # NSE answers missing days with an HTML page


def test_percentile():
    assert percentile(5, [1, 2, 3, 4, 6, 7, 8, 9, 10, 11]) == 40.0
    assert percentile(100, [1, 2, 3]) == 100.0 and percentile(0, [1, 2, 3]) == 0.0
    assert percentile(2, [1, 2, 3]) == pytest.approx(50.0)  # ties count half


def months_back(n: int) -> List[date]:
    out, y, m = [], date.today().year, date.today().month
    for _ in range(n):
        out.append(date(y, m, 2))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


@pytest.mark.asyncio
async def test_valuation_history_percentile_and_junk_pe_ignored():
    db = InMemoryDatabase()
    svc = ValuationService(db)
    days = sorted(months_back(60))  # 60 months, P/E rising 15 -> 33.6
    for i, d in enumerate(days):
        await svc._store(d, {"nifty50": {"pe": 15 + i * 0.3, "pb": 3, "dy": 1.2, "close": 100}})
    await svc._store(days[0] - timedelta(days=40), {"nifty50": {"pe": 44633.0, "pb": 1, "dy": 1, "close": 1}})  # junk
    snap = await svc.snapshot("nifty50")
    assert snap["pe"] == pytest.approx(15 + 59 * 0.3) and snap["samples"] == 60  # junk row excluded
    assert snap["percentile"] > 95 and snap["high"] < 100  # latest is the highest ever seen
    assert snap["low"] == pytest.approx(15.0)
    assert await svc.snapshot("midcap150") is None


@pytest.mark.asyncio
async def test_percentile_withheld_when_history_is_too_short():
    db = InMemoryDatabase()
    svc = ValuationService(db)
    for i, d in enumerate(sorted(months_back(12))):
        await svc._store(d, {"nifty50": {"pe": 20 + i, "pb": 3, "dy": 1, "close": 1}})
    snap = await svc.snapshot("nifty50")
    assert snap["samples"] == 12 and snap["percentile"] is None  # < 36 monthly points: don't pretend


@pytest.mark.asyncio
async def test_ensure_history_and_update_latest_use_nse_files():
    seen: List[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path.rsplit("_", 1)[-1])
        return httpx.Response(200, text=csv_for(21.0))

    svc = ValuationService(InMemoryDatabase(), transport=httpx.MockTransport(handler))
    got = await svc.ensure_history(budget_seconds=20)
    assert got["missing_months"] == 0 and got["added"] > 100  # one sample per month since 2016-01
    again = await svc.ensure_history(budget_seconds=20)
    assert again["added"] == 0  # idempotent: nothing refetched
    assert await svc.update_latest() is not None
    assert (await svc.snapshot("nifty50"))["percentile"] is not None


# --------------------------------------------------------------------------------- advisor rules


def snap(pct: Optional[float], pe: float = 21.0, label: str = "Nifty 50") -> Dict:
    return {"label": label, "pe": pe, "percentile": pct, "samples": 120}


def test_bands_and_dip_effects():
    assert valuation_effect(5)[0] == 0.5 and valuation_effect(20)[0] == 0.25 and valuation_effect(50)[0] == 0.0
    assert valuation_effect(80)[0] == -0.25 and valuation_effect(95)[0] == -0.5 and valuation_effect(None) is None
    assert dip_effect(25)[0] == 0.25 and dip_effect(12)[0] == 0.10 and dip_effect(2)[0] == 0.0 and dip_effect(None)[0] == 0.0


def test_rounding_is_half_up_and_respects_minimum():
    assert round_step(0.625) == 0.75 and round_step(-0.625) == -0.75 and round_step(0.1) == 0.0
    assert round_amount(6250, 5000) == 6250 and round_amount(5250, 5000) == 5250  # 250 steps for 5k-20k
    assert round_amount(1250, 1000) == 1300 and round_amount(1240, 1000) == 1200  # 100 steps under 5,000, half up
    assert round_amount(100, 1000) == 500  # never below Coin's minimum...
    assert round_amount(100, 300) == 300  # ...unless the SIP was smaller to begin with
    assert round_amount(31000, 30000) == 31000 and round_amount(31249, 30000) == 31000  # 500 steps above 20k


def test_cheap_market_raises_sip_within_limits():
    a = advise_equity(5000, 5000, snap(10), drawdown_pct=22, flex=0.5)
    assert a["multiplier"] == 1.5 and a["action"] == "increase" and a["suggested"] == 7500  # 0.5 + 0.25 clamped at +50%
    assert "cheaper than 90%" in a["signals"][0]["text"] and "22.0% below" in a["signals"][1]["text"]
    narrow = advise_equity(5000, 5000, snap(10), drawdown_pct=22, flex=0.25)
    assert narrow["multiplier"] == 1.25 and narrow["suggested"] == 6250  # the user's limit wins


def test_expensive_market_trims_but_never_below_half_or_to_zero():
    a = advise_equity(10000, 10000, snap(97), drawdown_pct=0, flex=0.5)
    assert a["multiplier"] == 0.5 and a["suggested"] == 5000 and a["action"] == "decrease"
    assert advise_equity(600, 600, snap(97), 0, 0.5)["suggested"] == 500  # stays at the minimum, never 0


def test_small_changes_are_ignored():
    a = advise_equity(5000, 5000, snap(55), drawdown_pct=3)  # fairly valued, near high
    assert a["action"] == "keep" and a["suggested"] == 5000 and a["multiplier"] == 1.0
    # already close to the suggestion: a 5% gap is noise
    assert advise_equity(5000, 6000, snap(20), 5)["action"] == "keep"  # suggests 6250, you're at 6000: +4%


def test_suggestions_never_compound_on_the_previous_suggestion():
    first = advise_equity(5000, 5000, snap(10), 0)  # -> 7500? valuation +0.5
    again = advise_equity(5000, first["suggested"], snap(10), 0)  # you followed it; same market, same base
    assert again["suggested"] == first["suggested"] and again["action"] == "keep"


def test_weak_fund_is_never_topped_up_even_when_cheap():
    a = advise_equity(5000, 5000, snap(5), 25, 0.5, quality="Weak, worth reviewing")
    assert a["action"] == "keep" and "rated Weak" in a["note"]
    assert advise_equity(5000, 5000, snap(97), 0, 0.5, quality="Weak, worth reviewing")["action"] == "decrease"  # trimming is fine


def test_missing_valuation_halves_the_signal_and_says_so():
    a = advise_equity(5000, 5000, None, drawdown_pct=22, flex=0.5)
    assert a["multiplier"] == 1.0 + round_step(0.25 * 0.5) and "unavailable" in a["signals"][0]["text"]
    thin = advise_equity(5000, 5000, snap(None), 0)
    assert thin["multiplier"] == 1.0 and "not enough history" in thin["signals"][0]["text"]


def test_flex_zero_turns_suggestions_off():
    assert advise_unadjusted("suggestions are switched off in settings", 5000)["action"] == "keep"
    assert advise_equity(5000, 5000, snap(5), 25, flex=0.0)["suggested"] == 5000


def test_cheap_but_at_its_high_holds_back_one_step_and_never_turns_into_a_sell():
    a = advise_equity(5000, 5000, snap(20), drawdown_pct=0.5)  # cheap P/E (+0.25), but the index is at its high
    assert a["action"] == "keep" and a["multiplier"] == 1.0
    assert any("at its 52-week high" in sig["text"] and sig["effect"] == -0.25 for sig in a["signals"])
    deep = advise_equity(5000, 5000, snap(5), drawdown_pct=0.5)  # very cheap (+0.5): still a smaller increase
    assert deep["multiplier"] == 1.25 and deep["suggested"] == 6250
    fair = advise_equity(5000, 5000, snap(50), drawdown_pct=0.5)  # fairly valued: nothing to hold back
    assert fair["multiplier"] == 1.0 and not any(sig["name"] == "At its high" for sig in fair["signals"])
    pricey = advise_equity(10000, 10000, snap(97), drawdown_pct=0.0)  # expensive and at its high: trim as usual
    assert pricey["multiplier"] == 0.5 and pricey["action"] == "decrease"
    off_high = advise_equity(5000, 5000, snap(20), drawdown_pct=3.5)  # 3.5% below its high: no brake
    assert off_high["multiplier"] == 1.25


def test_gold_follows_allocation_gap_and_only_adds_when_price_allows():
    below = advise_gold(2000, 2000, gold_weight_pct=2, target_pct=10, below_200dma=True, range_pos=0.5)
    assert below["action"] == "increase" and below["suggested"] == 3000 and "below its 200-day" in below["signals"][-1]["text"]
    assert advise_gold(2000, 2000, 9, 10, range_pos=0.5)["action"] == "keep"  # within 3 points of target


def test_gold_is_only_trimmed_when_its_price_is_high():
    high = advise_gold(2000, 2000, 20, 10, range_pos=0.9)  # overweight and near its 52-week high: trim
    assert high["action"] == "decrease" and high["suggested"] == 1000 and "fair time to trim" in high["signals"][-1]["text"]
    mid = advise_gold(2000, 2000, 20, 10, range_pos=0.5)  # overweight but price is mid-range: hold
    assert mid["action"] == "keep" and "won't suggest selling" in mid["signals"][-1]["text"]
    unknown = advise_gold(2000, 2000, 20, 10, range_pos=None)  # can't see the price: hold, say so
    assert unknown["action"] == "keep" and "couldn't read" in unknown["signals"][-1]["text"]


def test_gold_near_its_52_week_low_leans_towards_buying_even_when_overweight():
    low = advise_gold(2000, 2000, 60, 10, range_pos=0.05)  # 60% vs 10% target, but price is at the bottom
    assert low["action"] == "increase" and low["suggested"] == 2500
    assert "bottom of its 52-week" in low["signals"][-1]["text"] and "pausing the trim" in low["signals"][-1]["text"]
    on_target = advise_gold(2000, 2000, 10, 10, range_pos=0.05)  # on target: still a small buy near the lows
    assert on_target["action"] == "increase" and on_target["suggested"] == 2500
    capped = advise_gold(2000, 2000, 60, 10, flex=0.1, range_pos=0.05)  # the user's limit still wins
    assert capped["suggested"] == 2000
    added_less = advise_gold(2000, 2000, 2, 10, range_pos=0.95)  # underweight but at its high: one step less
    assert added_less["multiplier"] == 1.25 and "step less" in added_less["signals"][-1]["text"]


def test_asset_mix_and_gold_note():
    w = asset_mix({"equity": 80, "gold": 5, "other": 15})
    assert w == {"equity": 80.0, "gold": 5.0, "other": 15.0}
    assert "5.0% of your money against a 10% target" in mix_note(w, 10)
    assert "above your 10% target" in mix_note({"gold": 15.0}, 10)
    assert mix_note({"gold": 9.0}, 10) is None
    assert asset_mix({"equity": 0, "gold": 0, "other": 0}) == {"equity": 0, "gold": 0, "other": 0}


# ------------------------------------------------------------------------------- advisor service


def mk(id_, name, category=None, type_=InstrumentType.MUTUAL_FUND, symbol=None):
    return Instrument(_id=id_, type=type_, symbol=symbol or id_, company_name=name, category=category, scheme_code=id_)


def test_classification_and_index_mapping():
    assert asset_class(mk("1", "SBI Gold Fund - Direct", "Other Scheme - FoF Domestic")) == "gold"
    assert asset_class(mk("2", "Nippon ETF Gold BeES", type_=InstrumentType.STOCK, symbol="GOLDBEES")) == "gold"
    assert asset_class(mk("3", "TCS", type_=InstrumentType.STOCK, symbol="TCS")) == "equity"
    assert asset_class(mk("4", "PP Flexi Cap", "Equity Scheme - Flexi Cap Fund")) == "equity"
    assert asset_class(mk("5", "SBI Liquid Fund", "Debt Scheme - Liquid Fund")) == "other"
    assert asset_class(mk("6", "ICICI US Bluechip Equity", "Equity Scheme - Large Cap Fund")) == "other"
    assert asset_class(mk("7", "HDFC Balanced Advantage", "Hybrid Scheme - Dynamic Asset Allocation")) == "other"
    assert valuation_key_for("Equity Scheme - Small Cap Fund", "X Small Cap") == "smallcap250"
    assert valuation_key_for("Equity Scheme - Mid Cap Fund", "X Mid Cap") == "midcap150"
    assert valuation_key_for("Equity Scheme - Large & Mid Cap Fund", "X Large & Mid Cap") == "nifty500"
    assert valuation_key_for("Equity Scheme - Large Cap Fund", "X Large Cap") == "nifty50"
    assert valuation_key_for("Other Scheme - Index Funds", "UTI Nifty 50 Index Fund") == "nifty50"
    assert valuation_key_for("Equity Scheme - Flexi Cap Fund", "PP Flexi Cap") == "nifty500"


def test_next_sip_date():
    sip = SimpleNamespace(next_instalment=None, day_of_month=7)
    assert next_sip_date(sip, date(2026, 12, 1)) == date(2026, 12, 7)
    assert next_sip_date(sip, date(2026, 12, 7)) == date(2026, 12, 7)
    assert next_sip_date(sip, date(2026, 12, 8)) == date(2027, 1, 7)  # rolls over the year end
    sip.next_instalment = "2026-12-20"
    assert next_sip_date(sip, date(2026, 12, 1)) == date(2026, 12, 20)  # an imported date wins
    sip.next_instalment = "2026-11-20"  # stale -> falls back to day-of-month
    assert next_sip_date(sip, date(2026, 12, 1)) == date(2026, 12, 7)


class FakeYahoo:
    def __init__(self, closes: List[float]) -> None:
        self.closes = closes

    async def get_close_series(self, symbol, start, end):
        d = date.fromisoformat(end)
        return [((d - timedelta(days=len(self.closes) - i)).isoformat(), c) for i, c in enumerate(self.closes)]


async def seed_valuation(db, pe_now: float):
    """60 monthly points ranging 20-30; `pe_now` as the latest, so its percentile is controllable."""
    svc = ValuationService(db)
    days = sorted(months_back(60))
    for i, d in enumerate(days):
        pe = pe_now if i == len(days) - 1 else 20 + (i % 11)
        await svc._store(d, {k: {"pe": pe, "pb": 3, "dy": 1, "close": 1} for k in ("nifty50", "nifty500", "midcap150", "smallcap250")})
    await svc._store(date.today(), {k: {"pe": pe_now, "pb": 3, "dy": 1, "close": 1} for k in ("nifty50", "nifty500", "midcap150", "smallcap250")})


async def portfolio(db):
    svc = PortfolioService(db)
    repo = InstrumentRepository(db)
    specs = [("mf_1", "PP Flexi Cap Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund", 5000),
             ("mf_2", "SBI Gold Fund - Direct Plan - Growth", "Other Scheme - FoF Domestic", 2000),
             ("mf_3", "SBI Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", 1000)]
    for id_, name, cat, amt in specs:
        inst = mk(id_, name, cat)
        await repo.upsert(inst)
        await svc.record_transaction(id_, TransactionType.BUY, "2026-01-01", Decimal("10"), Decimal("100"))  # ₹1,000 each
        await svc.create_sip(id_, Decimal(amt), SipFrequency.MONTHLY, 7, "2026-01-07")
    return svc


class StubQuotes:
    async def get_latest_quote(self, inst):
        from backend.app.models.schemas import DataFreshness, MarketQuote

        return MarketQuote(instrument_id=inst.id, symbol=inst.symbol, price=100.0, source="t", freshness=DataFreshness.LAST_CLOSE)


@pytest.mark.asyncio
async def test_advisor_end_to_end_with_stubbed_data():
    db = InMemoryDatabase()
    await seed_valuation(db, pe_now=21.0)  # 21 sits near the low end of 20-30 -> cheap
    svc = await portfolio(db)
    svc.data_service = StubQuotes()
    adv = AdvisorService(db, yahoo=FakeYahoo([100.0] * 120 + [80.0] * 140))  # index 20% off its high
    adv.portfolio = svc
    data = await adv.advise(1)
    by_name = {i["name"][:6]: i for i in data["sips"]}
    flexi, gold, liquid = by_name["PP Fle"], by_name["SBI Go"], by_name["SBI Li"]
    assert flexi["action"] == "increase" and flexi["suggested"] > 5000 and flexi["base"] == 5000
    assert gold["class"] == "gold" and liquid["action"] == "keep" and "own mix" in liquid["signals"][0]["text"]
    # first sight of a SIP records today's amount as its normal; changing the SIP later does not move the base
    sip = (await svc.sips.list_all())[0]
    assert sip.base_amount == str(Decimal(sip.amount)) or float(sip.base_amount) == float(sip.amount)
    # settings: flex off => no suggestions at all
    s = await BotStateRepository(db).get_or_create(1)
    s.sip_flex_pct = 0
    await BotStateRepository(db).upsert(s)
    off = await adv.advise(1)
    assert all(i["action"] == "keep" for i in off["sips"])


@pytest.mark.asyncio
async def test_review_is_due_only_in_the_window_and_only_once():
    db = InMemoryDatabase()
    svc = await portfolio(db)
    adv = AdvisorService(db, yahoo=FakeYahoo([]))
    adv.portfolio = svc
    assert len(await adv.due_for_review(date(2026, 12, 4))) == 3  # SIPs on the 7th: 3 days away
    assert await adv.due_for_review(date(2026, 12, 7)) == []  # due today: too late to advise
    assert await adv.due_for_review(date(2026, 11, 20)) == []  # too early
    sips = await adv.due_for_review(date(2026, 12, 4))
    for s in sips:
        await adv.mark_reviewed(s, date(2026, 12, 4))
    assert await adv.due_for_review(date(2026, 12, 5)) == []  # already reviewed this cycle
    assert len(await adv.due_for_review(date(2027, 1, 4))) == 3  # next cycle is fresh
    sips[0].status = SipStatus.PAUSED
    await svc.sips.upsert(sips[0])
    assert len(await adv.due_for_review(date(2027, 1, 4))) == 2  # paused SIPs are never reviewed


# ----------------------------------------------------------------------------------- fund screener


def row(name, r5, b5, r3=None, b3=None, r10=None, b10=None, aum=2000.0, ir5=None, single=False, bench="Nifty 500 TRI"):
    return {"name": name, "benchmark": bench, "aum": aum, "r1": 5.0, "r3": r3, "r5": r5, "r10": r10, "b1": 4.0, "b3": b3,
            "b5": b5, "b10": b10, "ir3": None, "ir5": ir5, "nav": 10.0, "single_plan": single}


def test_active_screen_ranks_by_consistency_and_requires_a_5y_edge():
    rows = [
        row("Steady Fund", 16, 12, 15, 11, 14, 12, ir5=0.8),       # beats in all 3 periods + steady edge
        row("Lucky Fund", 20, 12, 5, 11, None, None, ir5=0.1),      # big 5Y but lost over 3Y
        row("Laggard Fund", 9, 12, 8, 11, 10, 12, ir5=-0.2),        # trails over 5Y: excluded
        row("Tiny Fund", 30, 12, 30, 11, aum=100.0),                # below the size floor: excluded
        row("Etf Like", 16, 12, 15, 11, single=True),               # no Direct plan: not an active-fund candidate
        row("Young Fund", None, None, 12, 10),                      # no 5Y history: excluded
    ]
    res = screen_active(rows)
    assert [p["name"] for p in res["picks"]] == ["Steady Fund", "Lucky Fund"]
    assert res["universe"] == 5 and res["eligible"] == 3 and res["beat_5y"] == 2  # Laggard counted but doesn't beat
    top = res["picks"][0]
    assert top["passed"] == 4 and top["of"] == 4 and "steady edge" in top["summary"]
    assert res["picks"][1]["gaps"]["3Y"] < 0  # the 'lucky' fund is shown with its weak 3Y, not hidden


def test_index_screen_ranks_by_gap_and_splits_funds_from_etfs():
    rows = [
        row("Cheap Index Fund", 9.6, 9.76, aum=3000, bench="Nifty 50 TRI"),
        row("Pricey Index Fund", 9.0, 9.76, aum=9000, bench="Nifty 50 TRI"),
        row("Nifty 50 ETF", 9.72, 9.76, aum=50000, bench="Nifty 50 TRI", single=True),
        row("Next 50 Fund", 12, 12.4, bench="Nifty Next 50 TRI"),
        row("Tiny Index", 9.7, 9.76, aum=10, bench="Nifty 50 TRI"),
    ]
    funds = screen_index(rows, "Nifty 50 TRI", single_plan=False)
    assert [p["name"] for p in funds["picks"]] == ["Cheap Index Fund", "Pricey Index Fund"]  # no ETF, no tiny, no other index
    assert funds["spread"] == pytest.approx(0.6) and "0.16% a year behind" in funds["picks"][0]["summary"]
    etfs = screen_index(rows, "Nifty 50 TRI", single_plan=True)
    assert [p["name"] for p in etfs["picks"]] == ["Nifty 50 ETF"]


def test_gold_screen_and_every_screen_runs_on_empty_data():
    gold = [row("A Gold ETF", 20.3, 21.2, aum=1500, bench="Gold Index", single=True),
            row("B Silver ETF", 25, 26, aum=1500, bench="Gold Index", single=True)]
    res = run_screen("gold", gold)
    assert [p["name"] for p in res["picks"]] == ["A Gold ETF"]  # name filter keeps non-gold out
    for key in (k for k, spec in SCREENS.items() if spec["mode"] != "debt"):  # debt has its own service and tests
        out = run_screen(key, [])
        assert out["picks"] == [] and out["eligible"] == 0 and out["title"]


def test_compact_uses_regular_figures_for_single_price_etfs():
    raw = [
        {"schemeName": "Direct Fund", "benchmark": "B", "dailyAUM": 900, "navDirect": 10, "navRegular": 9,
         "return5YearDirect": 12.0, "return5YearRegular": 11.0, "return5YearBenchmark": 10.0},
        {"schemeName": "Gold ETF", "benchmark": "Gold Index", "dailyAUM": 500, "navDirect": None, "navRegular": 100,
         "return5YearDirect": None, "return5YearRegular": 19.9, "return5YearBenchmark": 21.2},
        {"schemeName": "Dead Fund", "navDirect": None, "navRegular": None},
    ]
    rows = {r["name"]: r for r in compact(raw)}
    assert rows["Direct Fund"]["r5"] == 12.0 and not rows["Direct Fund"]["single_plan"]
    assert rows["Gold ETF"]["r5"] == 19.9 and rows["Gold ETF"]["single_plan"] and rows["Gold ETF"]["b5"] == 21.2
    assert "Dead Fund" not in rows


@pytest.mark.asyncio
async def test_performance_provider_walks_back_to_a_date_with_data_retries_and_caches():
    calls: List[str] = []
    payload = [{"schemeName": "F", "benchmark": "B", "dailyAUM": 1000, "navDirect": 1, "return5YearDirect": 12.0}]

    def handler(req: httpx.Request) -> httpx.Response:
        import json

        d = json.loads(req.content)["reportDate"]
        calls.append(d)
        if len(calls) == 1:
            return httpx.Response(503)                       # transient failure -> retried
        if len(calls) <= 3:
            return httpx.Response(200, json={"data": []})    # newest days not published yet -> walk back
        return httpx.Response(200, json={"data": payload})

    db = InMemoryDatabase()
    prov = AmfiPerformanceProvider(db, transport=httpx.MockTransport(handler))
    rows = await prov.fetch(1, 3)
    assert [r["name"] for r in rows] == ["F"] and len(set(calls)) >= 2  # moved to an earlier report date
    n = len(calls)
    assert await prov.fetch(1, 3) == rows and len(calls) == n  # served from cache


@pytest.mark.asyncio
async def test_performance_provider_uses_an_old_saved_copy_when_amfi_is_down():
    from datetime import datetime, timedelta

    def down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    rows = [{"name": "Saved small cap", "aum": 5000}]
    db = InMemoryDatabase()
    await db["performance_cache"].update_one(
        {"_id": "1:6"}, {"$set": {"_id": "1:6", "at": datetime.utcnow() - timedelta(days=2), "rows": rows}}, upsert=True)
    prov = AmfiPerformanceProvider(db, transport=httpx.MockTransport(down))
    assert await prov.fetch(1, 6) == rows and prov.stale_since is not None  # expired but AMFI is down: serve it, flagged
    with pytest.raises(httpx.HTTPError):
        await prov.fetch(1, 5)  # nothing saved for this one: a real error
    assert prov.stale_since is None
    await db["performance_cache"].update_one({"_id": "1:6"}, {"$set": {"at": datetime.utcnow() - timedelta(days=60)}})
    with pytest.raises(httpx.HTTPError):
        await prov.fetch(1, 6)  # too old to trust


# ----------------------------------------------------------------------------------- stock screen


GOOD = {"symbol": "GOOD", "name": "Good Ltd", "sector": "Technology", "roe": 0.30, "debt_equity": 20.0, "margin": 0.20,
        "earnings_growth": 0.15, "pe": 22.0, "price": 80.0, "high_52w": 100.0}


def test_five_checks_and_unknowns_are_never_passes():
    assert [c["ok"] for c in stock_checks(GOOD)] == [True] * 5
    s = score_stock(GOOD)
    assert s["passed"] == 5 and s["known"] == 5 and s["pullback_pct"] == pytest.approx(20.0)
    sparse = dict(GOOD, roe=None, earnings_growth=None)
    assert score_stock(sparse)["known"] == 3 and rank_stocks([sparse])["picks"] == []  # not enough data to shortlist
    bad = dict(GOOD, roe=0.05, pe=80, debt_equity=300.0)
    assert [c["ok"] for c in stock_checks(bad)] == [False, True, True, False, False]


def test_banks_skip_the_debt_check_instead_of_failing_it():
    bank = dict(GOOD, sector="Financial Services", debt_equity=900.0)
    debt = next(c for c in stock_checks(bank) if c["key"] == "debt")
    assert debt["ok"] is None and "not meaningful" in debt["detail"]
    assert score_stock(bank)["passed"] == 4 and score_stock(bank)["known"] == 4
    assert len(rank_stocks([bank])["picks"]) == 1  # 4 of 4 known still qualifies


def test_ranking_caps_extreme_roe_and_prefers_cheaper_on_ties():
    a = dict(GOOD, symbol="A", roe=0.95, pe=30.0)   # extreme ROE should not automatically win
    b = dict(GOOD, symbol="B", roe=0.45, pe=12.0)
    c = dict(GOOD, symbol="C", roe=0.45, pe=25.0)
    d = dict(GOOD, symbol="D", roe=0.10)           # fails ROE, 4/5
    order = [p["symbol"] for p in rank_stocks([a, b, c, d])["picks"]]
    assert order[:3] == ["B", "C", "A"] or order[:3] == ["B", "A", "C"]  # capped ROE ties break on lower P/E
    assert order[-1] == "D" and rank_stocks([a, b, c, d], top=2)["passing"] == 4


def test_universe_parsing_and_chunked_refresh():
    text = ("Company Name,Industry,Symbol,Series,ISIN Code\nAlpha Ltd.,IT,ALPHA,EQ,X\nBeta Ltd.,Auto,BETA,EQ,Y\n"
            "Odd Ltd.,IT,ODD,BE,Z\n")
    assert [s["symbol"] for s in parse_universe(text)] == ["ALPHA", "BETA"]  # non-EQ series dropped


@pytest.mark.asyncio
async def test_refresh_chunk_fetches_oldest_first_within_budget_and_skips_failures():
    class FakeY:
        def __init__(self):
            self.asked: List[str] = []

        async def get_fundamentals(self, sym):
            self.asked.append(sym)
            return None if sym == "BETA" else dict(GOOD, symbol=sym)

    text = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "".join(f"{n} Ltd.,IT,{n},EQ,X\n" for n in ("ALPHA", "BETA", "GAMMA"))
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=text))
    y = FakeY()
    svc = StockIdeasService(InMemoryDatabase(), yahoo=y, transport=transport)
    r = await svc.refresh_chunk(max_stocks=2)
    assert y.asked == ["ALPHA", "BETA"] and r["fetched"] == 1 and r["failed"] == 1
    r2 = await svc.refresh_chunk(max_stocks=5)
    assert "GAMMA" in y.asked and "ALPHA" not in y.asked[2:]  # ALPHA is fresh; only the missing ones are fetched
    ideas = await svc.ideas()
    assert {p["symbol"] for p in ideas["picks"]} == {"ALPHA", "GAMMA"} and ideas["universe"] == 3
