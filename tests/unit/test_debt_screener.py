"""Debt fund shortlist: NAV analysis, ranking rules, and the MFapi-backed service (offline, with a fake MFapi)."""

from datetime import date, timedelta

import httpx
import pytest

from backend.app.analysis.debt_screener import (
    KINDS,
    analyse_nav,
    build_result,
    is_direct_growth,
    rank_kind,
)
from backend.app.database.connection import InMemoryDatabase
from backend.app.services.debt_screener_service import DebtScreenerService
from backend.app.utils.market_calendar import today_ist

TODAY = date(2026, 12, 2)


def nav_rows(daily_pct: float, days: int = 1150, end: date = TODAY, shock_at: int = None, shock_pct: float = 0.0):
    """Oldest-first NAV history growing daily_pct a day, as MFapi rows (newest first, dd-mm-yyyy)."""
    nav, rows = 100.0, []
    for i in range(days):
        if shock_at is not None and i == shock_at:
            nav *= 1 - shock_pct / 100.0
        nav *= 1 + daily_pct / 100.0
        rows.append({"date": (end - timedelta(days=days - 1 - i)).strftime("%d-%m-%Y"), "nav": f"{nav:.5f}"})
    return rows[::-1]


def test_names_must_be_direct_growth_and_not_a_special_plan():
    assert is_direct_growth("HDFC Liquid Fund - Direct Plan - Growth Option")
    assert not is_direct_growth("HDFC Liquid Fund - Regular Plan - Growth")
    assert not is_direct_growth("HDFC Liquid Fund - Direct Plan - IDCW")
    assert not is_direct_growth("Bharat Bond ETF - Direct - Growth")
    assert not is_direct_growth("Some Fund - Segregated Portfolio - Direct - Growth")


def test_analyse_nav_measures_returns_and_the_worst_fall():
    s = analyse_nav(nav_rows(0.02), TODAY)  # ~7.6% a year, never falls
    assert 7.0 < s["cagr3"] < 8.2 and 7.0 < s["cagr1"] < 8.2 and s["max_fall"] == 0.0
    shocked = analyse_nav(nav_rows(0.02, shock_at=600, shock_pct=3.0), TODAY)  # a 3% one-day drop (a default, say)
    assert shocked["max_fall"] == pytest.approx(3.0, abs=0.05)


def test_analyse_nav_rejects_stale_young_and_sparse_funds():
    assert analyse_nav(nav_rows(0.02, end=TODAY - timedelta(days=30)), TODAY) is None  # closed or merged: no recent NAV
    assert analyse_nav(nav_rows(0.02, days=400), TODAY) is None  # under three years old
    assert analyse_nav(nav_rows(0.02)[:50], TODAY) is None  # too few points
    assert analyse_nav([{"date": "bad", "nav": "x"}] * 200, TODAY) is None


def fund(name, cagr3, fall, cagr1=7.0):
    return {"name": name, "cagr3": cagr3, "cagr1": cagr1, "max_fall": fall}


def test_ranking_drops_funds_that_ever_fell_hard_then_orders_by_return():
    funds = [fund("A", 7.0, 0.01), fund("B", 7.4, 0.02), fund("Credit event", 8.5, 2.5), fund("C", 7.2, 0.01)]
    picks = rank_kind("liquid", funds)  # liquid funds should basically never fall: 2.5% is a red flag
    assert [p["name"] for p in picks] == ["B", "C"]  # best two; the high-return one with the scare is out
    assert [p["name"] for p in rank_kind("short", [fund("Short", 7.5, 0.9), fund("Bad", 9.0, 3.0)])] == ["Short"]
    assert rank_kind("liquid", []) == []


def test_build_result_has_a_section_per_kind_and_flags_empty():
    res = build_result({"liquid": [fund("A", 7.0, 0.0)]})
    assert [k["key"] for k in res["kinds"]] == list(KINDS) and res["empty"] is False
    assert res["kinds"][0]["picks"][0]["name"] == "A" and res["kinds"][1]["picks"] == []
    assert build_result({})["empty"] is True


# ----------------------------------------------------------------------------------------- the service, with a fake MFapi

SCHEMES = {
    1: ("Edelweiss Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", 0.019, None),
    2: ("Tata Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", 0.018, None),
    3: ("Blowup Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", 0.025, (600, 4.0)),   # had a bad fall
    4: ("Old Liquid Fund - Direct Plan - Growth", "Debt Scheme - Liquid Fund", 0.02, "stale"),          # merged away
    5: ("Tata Money Market Fund - Direct Plan - Growth", "Debt Scheme - Money Market Fund", 0.021, None),
    6: ("ICICI Prudential Short Term Fund - Direct Plan - Growth", "Debt Scheme - Short Duration Fund", 0.022, None),
    7: ("Some Equity Fund - Direct Plan - Growth", "Equity Scheme - Flexi Cap Fund", 0.05, None),        # wrong category
}


def fake_mfapi(fail_first_for=()):
    seen = set()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        today = today_ist()
        if path == "/mf/search":
            q = request.url.params["q"].lower()
            hits = [{"schemeCode": c, "schemeName": v[0]} for c, v in SCHEMES.items()
                    if all(w in v[0].lower() for w in q.replace("direct growth", "").split())]
            return httpx.Response(200, json=hits)
        code = int(path.rsplit("/", 1)[1])
        if code in fail_first_for and code not in seen:  # MFapi throttling: the first call for this fund fails
            seen.add(code)
            return httpx.Response(503, text="busy")
        name, cat, daily, odd = SCHEMES[code]
        end = today - timedelta(days=40) if odd == "stale" else today
        shock = odd if isinstance(odd, tuple) else (None, 0.0)
        rows = nav_rows(daily, end=end, shock_at=shock[0], shock_pct=shock[1])
        return httpx.Response(200, json={"meta": {"scheme_name": name, "scheme_category": cat, "fund_house": "X"},
                                         "data": rows})

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import asyncio

    async def instant(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", instant)


@pytest.mark.asyncio
async def test_service_finds_checks_and_ranks_funds_per_category():
    svc = DebtScreenerService(None, transport=fake_mfapi())
    res = build_result(await svc.refresh())
    by = {k["key"]: [p["name"] for p in k["picks"]] for k in res["kinds"]}
    assert by["liquid"] == ["Edelweiss Liquid Fund - Direct Plan - Growth", "Tata Liquid Fund - Direct Plan - Growth"]
    assert by["money"] == ["Tata Money Market Fund - Direct Plan - Growth"]
    assert by["short"] == ["ICICI Prudential Short Term Fund - Direct Plan - Growth"]
    assert all("Blowup" not in n and "Old Liquid" not in n and "Equity" not in n for names in by.values() for n in names)


@pytest.mark.asyncio
async def test_service_is_resumable_within_a_time_budget(monkeypatch):
    """A Vercel function can't run for a minute, so each call does some work, saves it, and the next call continues."""
    import backend.app.services.debt_screener_service as mod

    monkeypatch.setattr(mod, "BATCH", 2)
    db = InMemoryDatabase()
    svc = DebtScreenerService(db, transport=fake_mfapi())
    calls, result = 0, None
    while result is None:
        result = await svc.refresh(budget_seconds=0.0)  # no time at all: still does one round of work per call
        calls += 1
        assert calls < 20
        if result is None:
            p = await svc.progress()
            assert 0 < p["done"] < p["total"] and await db["debt_screen_cache"].find_one({"_id": "progress"})
    assert calls > 1  # it really did take several calls
    assert {f["name"] for funds in result.values() for f in funds} >= {"Edelweiss Liquid Fund - Direct Plan - Growth"}
    assert await db["debt_screen_cache"].find_one({"_id": "progress"}) is None  # cleaned up
    assert await db["debt_screen_cache"].find_one({"_id": "debt"})


@pytest.mark.asyncio
async def test_screen_says_pending_until_done_then_serves_the_list(monkeypatch):
    import backend.app.services.debt_screener_service as mod
    from backend.app.services.debt_screener_service import DebtPending

    monkeypatch.setattr(mod, "BATCH", 2)
    db = InMemoryDatabase()
    svc = DebtScreenerService(db, transport=fake_mfapi())
    with pytest.raises(DebtPending) as first:
        await svc.screen(budget_seconds=0.0)
    assert 0 < first.value.done < first.value.total
    for _ in range(20):
        try:
            res = await svc.screen(budget_seconds=0.0)
            break
        except DebtPending:
            continue
    assert not res["empty"]


@pytest.mark.asyncio
async def test_a_fund_that_keeps_failing_is_given_up_on_not_looped_forever():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/mf/search":
            q = request.url.params["q"].lower()
            hits = [{"schemeCode": c, "schemeName": v[0]} for c, v in SCHEMES.items()
                    if all(w in v[0].lower() for w in q.replace("direct growth", "").split())]
            return httpx.Response(200, json=hits)
        if request.url.path.endswith("/1"):
            return httpx.Response(503, text="always busy")
        return fake_mfapi().handle_request(request)

    svc = DebtScreenerService(None, transport=httpx.MockTransport(handler))
    by_kind = await svc.refresh()
    names = {f["name"] for funds in by_kind.values() for f in funds}
    assert "Edelweiss Liquid Fund - Direct Plan - Growth" not in names and "Tata Liquid Fund - Direct Plan - Growth" in names


@pytest.mark.asyncio
async def test_service_retries_funds_whose_first_request_failed():
    svc = DebtScreenerService(None, transport=fake_mfapi(fail_first_for=(1, 5)))
    by_kind = await svc.refresh()
    names = {f["name"] for funds in by_kind.values() for f in funds}
    assert "Edelweiss Liquid Fund - Direct Plan - Growth" in names and "Tata Money Market Fund - Direct Plan - Growth" in names


@pytest.mark.asyncio
async def test_service_caches_and_falls_back_to_a_stale_cache():
    db = InMemoryDatabase()
    svc = DebtScreenerService(db, transport=fake_mfapi())
    first = await svc.screen()
    assert not first["empty"] and await db["debt_screen_cache"].find_one({"_id": "debt"})

    def down(request):
        return httpx.Response(503, text="down")

    # fresh cache: answered without touching MFapi at all
    offline = DebtScreenerService(db, transport=httpx.MockTransport(down))
    assert (await offline.screen())["kinds"][0]["picks"][0]["name"] == first["kinds"][0]["picks"][0]["name"]

    # cache older than two days but under a week, MFapi down: serve the old list rather than nothing
    from datetime import datetime

    await db["debt_screen_cache"].update_one({"_id": "debt"}, {"$set": {"at": datetime.utcnow() - timedelta(days=4)}})
    assert not (await offline.screen())["empty"]

    # nothing cached and MFapi down: a clear error, not an empty page
    with pytest.raises(RuntimeError):
        await DebtScreenerService(InMemoryDatabase(), transport=httpx.MockTransport(down)).screen()
