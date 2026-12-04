"""Phase 3 end-to-end flows through the real Telegram handlers: /advisor, monthly review, /find, /ideas."""

import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from harness import BotSession, buttons, texts  # noqa: E402
from test_bot_flows import fake_providers  # noqa: E402,F401  (autouse fixture: fake Yahoo + MFapi + in-memory DB)

from backend.app.data_sources.mfapi_provider import MfapiProvider  # noqa: E402
from backend.app.database.connection import db_manager  # noqa: E402
from backend.app.database.repositories import BotStateRepository  # noqa: E402


async def seed_advisor_world(monkeypatch):
    """A flexi-cap SIP, a cheap market (P/E near the bottom of its history) and an index near its high."""
    from backend.app.models.schemas import SipFrequency, TransactionType
    from backend.app.services.advisor_service import AdvisorService
    from backend.app.services.instrument_resolver import InstrumentResolver
    from backend.app.services.portfolio_service import PortfolioService
    from backend.app.services.valuation_service import ValuationService

    async def nothing(self, *a, **k):
        return None

    monkeypatch.setattr(ValuationService, "ensure_history", nothing)
    monkeypatch.setattr(ValuationService, "update_latest", nothing)
    val = ValuationService(db_manager.db)
    y, m, days = date.today().year, date.today().month, []
    for _ in range(60):
        days.append(date(y, m, 2))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys = ("nifty50", "nifty500", "midcap150", "smallcap250")
    for i, d in enumerate(sorted(days)):
        pe = 21.0 if i == 59 else 20 + (i % 11)
        await val._store(d, {k: {"pe": pe, "pb": 3, "dy": 1, "close": 1} for k in keys})
    await val._store(date.today(), {k: {"pe": 21.0, "pb": 3, "dy": 1, "close": 1} for k in keys})

    async def off_the_high(self, symbol):  # 8% below its high: no near-the-high brake, no dip bonus
        return 8.0

    monkeypatch.setattr(AdvisorService, "drawdown_pct", off_the_high)

    inst = await InstrumentResolver(db_manager.db).ensure_fund("119551")
    svc = PortfolioService(db_manager.db)
    await svc.record_transaction(inst.id, TransactionType.BUY, "2026-01-01", Decimal("20"), Decimal("50"))
    sip = await svc.create_sip(inst.id, Decimal("5000"), SipFrequency.MONTHLY, 7, "2026-01-07")
    return inst, sip, svc


@pytest.mark.asyncio
async def test_advisor_command_settings_and_base_amount(monkeypatch):
    inst, sip, svc = await seed_advisor_world(monkeypatch)
    s = BotSession()
    r = await s.say("/advisor")
    t = texts(r)
    assert "SIP Advisor" in t and "Test Flexi Cap Fund" in t and "Nifty 500: P/E 21.0" in t
    assert "5,000 → *₹6,250* (+25%)" in t and "cheaper than" in t and "Monthly total" in t
    assert f"fund:score:{inst.id}" in buttons(r) and "adv:settings" in buttons(r)

    # settings: switch suggestions off, then back on; set a gold target
    r = await s.press("adv:settings")
    assert "adv:flex:0" in buttons(r) and "adv:gold:15" in buttons(r)
    r = await s.press("adv:flex:0")
    assert "`off`" in texts(r)
    r = await s.press("adv:open")
    assert "switched off" in texts(r) and "→ *" not in texts(r)  # no suggestion arrows at all
    await s.press("adv:flex:50")
    await s.press("adv:gold:15")
    assert (await BotStateRepository(db_manager.db).get_or_create(4242)).gold_target_pct == 15.0

    # the user raised the SIP on Coin to 6,250: it is a "keep" and offers to make that the new normal
    sip = await svc.sips.get_by_id(sip.sip_id)  # reload: the advisor has saved the base amount since seeding
    assert float(sip.base_amount) == 5000.0
    sip.amount = "6250"
    await svc.sips.upsert(sip)
    r = await s.press("adv:open")
    assert f"adv:base:{sip.sip_id}" in buttons(r) and "Keep ₹6,250" in texts(r)
    r = await s.press(f"adv:base:{sip.sip_id}")
    assert "now the normal amount" in texts(r)
    assert float((await svc.sips.get_by_id(sip.sip_id)).base_amount) == 6250.0
    await s.close()


@pytest.mark.asyncio
async def test_monthly_sip_review_message_is_sent_once(monkeypatch):
    from backend.app.utils.market_calendar import today_ist
    from telegram_bot.handlers.advisor import send_sip_review

    inst, sip, svc = await seed_advisor_world(monkeypatch)
    sip.next_instalment = (today_ist() + timedelta(days=2)).isoformat()
    await svc.sips.upsert(sip)
    await BotStateRepository(db_manager.db).get_or_create(77)
    sent = []

    class FakeBot:
        async def send_message(self, **kw):
            sent.append(kw)

    assert await send_sip_review(FakeBot(), db_manager.db) == 1
    assert "SIP check-in" in sent[0]["text"] and "Test Flexi Cap Fund" in sent[0]["text"] and "6,250" in sent[0]["text"]
    assert "adv:open" in str(sent[0]["reply_markup"])
    assert await send_sip_review(FakeBot(), db_manager.db) == 0 and len(sent) == 1  # once per instalment

    off = await BotStateRepository(db_manager.db).get_or_create(77)
    off.notifications_enabled = False
    await BotStateRepository(db_manager.db).upsert(off)
    sip.next_instalment = (today_ist() + timedelta(days=3)).isoformat()  # a new cycle, but notifications are off
    await svc.sips.upsert(sip)
    assert await send_sip_review(FakeBot(), db_manager.db) == 0


def perf_row(name, r5, b5, aum=5000.0):
    return {"name": name, "benchmark": "Nifty 500 TRI", "aum": aum, "r1": 5.0, "r3": r5, "r5": r5, "r10": r5, "b1": 4.0,
            "b3": b5, "b5": b5, "b10": b5, "ir3": 0.4, "ir5": 0.5, "nav": 10.0, "single_plan": False}


@pytest.mark.asyncio
async def test_find_a_fund_flow_and_scorecard_followup(monkeypatch):
    from backend.app.data_sources.amfi_performance import AmfiPerformanceProvider
    from backend.app.data_sources.amfi_ter import AmfiTerProvider

    async def fetch(self, cat, sub):
        assert (cat, sub) == (1, 3)
        return [perf_row("Test Flexi Cap Fund", 16.0, 12.0), perf_row("Meh Flexi Cap Fund", 13.0, 12.5),
                perf_row("Bad Fund", 8.0, 12.0)]

    async def ter(self, fund_house, scheme_name):
        return {"direct_ter": 0.7, "regular_ter": 1.4, "date": "2026-11-26"}

    async def meta(self, code):  # give the fake fund an equity category so it is scored as an equity fund
        return {"scheme_name": "Test Flexi Cap Fund - Direct Plan - Growth", "fund_house": "Test AMC",
                "scheme_category": "Equity Scheme - Flexi Cap Fund"} if code == "119551" else {}

    monkeypatch.setattr(AmfiPerformanceProvider, "fetch", fetch)
    monkeypatch.setattr(AmfiTerProvider, "lookup", ter)
    monkeypatch.setattr(MfapiProvider, "get_scheme_meta", meta)
    s = BotSession()
    r = await s.say("/find")
    assert "find:run:flexi" in buttons(r) and "find:run:gold" in buttons(r) and "Find a good fund" in texts(r)
    r = await s.press("find:run:flexi")
    t = texts(r)
    assert "Flexi cap" in t and "Test Flexi Cap Fund" in t and "Meh Flexi Cap Fund" in t and "Bad Fund" not in t
    assert "2 of 3 funds" in t and "find:chk:flexi:0" in buttons(r) and "Past returns" in t
    r = await s.press("find:chk:flexi:0")
    assert "Cost" in texts(r) and "Beats its benchmark" in texts(r)  # the full scorecard for the top pick
    r = await s.press("find:menu")
    assert "find:run:large" in buttons(r)
    await s.close()


@pytest.mark.asyncio
async def test_gold_find_has_no_scorecard_button_and_data_outage_is_handled(monkeypatch):
    from backend.app.data_sources.amfi_performance import AmfiPerformanceProvider

    async def fetch(self, cat, sub):
        return [{"name": "X Gold ETF", "benchmark": "Gold Index", "aum": 1500.0, "r1": 1.0, "r3": 25.0, "r5": 20.3,
                 "r10": 14.0, "b1": 1.0, "b3": 26.0, "b5": 21.2, "b10": 15.0, "ir3": None, "ir5": None, "nav": 100.0,
                 "single_plan": True}]

    monkeypatch.setattr(AmfiPerformanceProvider, "fetch", fetch)
    s = BotSession()
    r = await s.press("find:run:gold")
    assert "X Gold ETF" in texts(r) and not any(b.startswith("find:chk:") for b in buttons(r))

    async def boom(self, cat, sub):
        raise RuntimeError("AMFI down")

    monkeypatch.setattr(AmfiPerformanceProvider, "fetch", boom)
    r = await s.press("find:run:large")
    assert "AMFI's data site is down" in texts(r)
    await s.close()


@pytest.mark.asyncio
async def test_stock_ideas_list_refresh_and_open(monkeypatch):
    from backend.app.data_sources.yahoo_provider import YahooFinanceProvider
    from backend.app.services.stock_ideas_service import StockIdeasService

    async def universe(self):
        return [{"symbol": "TCS", "name": "Tata Consultancy Services", "industry": "IT"},
                {"symbol": "INFY", "name": "Infosys", "industry": "IT"}]

    async def fundamentals(self, sym):
        return {"name": sym, "sector": "Technology", "roe": 0.3, "debt_equity": 10.0, "margin": 0.2,
                "earnings_growth": 0.15, "pe": 20.0, "price": 80.0, "high_52w": 100.0}

    monkeypatch.setattr(StockIdeasService, "universe", universe)
    monkeypatch.setattr(YahooFinanceProvider, "get_fundamentals", fundamentals)
    s = BotSession()
    r = await s.say("/ideas")
    assert "Nothing to show yet" in texts(r) and "idea:more" in buttons(r)
    r = await s.press("idea:more")
    t = texts(r)
    assert "TCS" in t and "INFY" in t and "5/5 checks" in t and "ROE 30%" in t and "20% below 52-week high" in t
    assert "idea:more" not in buttons(r)  # everything analysed; nothing more to fetch
    r = await s.press("idea:open:TCS")
    assert "TCS" in texts(r) and "1-year range" in texts(r)
    await s.close()


@pytest.mark.asyncio
async def test_home_and_more_menus_expose_phase3(monkeypatch):
    s = BotSession()
    r = await s.say("/start")
    assert len(buttons(r)) <= 6  # home stays at six buttons
    r = await s.press("menu:more")
    for b in ("adv:open", "find:menu", "idea:menu"):
        assert b in buttons(r)
    r = await s.say("/help")
    assert "/advisor" in texts(r) and "/find" in texts(r) and "/ideas" in texts(r)
    await s.close()


# ----------------------------------------------------------------------------- monthly plan


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True], ids=["polling", "webhook"])
async def test_plan_onboarding_skip_edit_and_enter_all(monkeypatch, webhook):
    await seed_advisor_world(monkeypatch)
    repo = BotStateRepository(db_manager.db)
    s = BotSession(webhook_mode=webhook)

    # first time: offered "enter my own" or "use the default"
    r = await s.say("/plan")
    assert "plan:enter" in buttons(r) and "plan:default" in buttons(r) and "Default plan (₹25,000" in texts(r)
    assert (await repo.get_or_create(4242)).plan is None

    # skip -> default plan saved, with an editor for every part
    r = await s.press("plan:default")
    assert "Using the default plan" in texts(r) and "₹25,000 a month" in texts(r)
    assert all(f"plan:edit:{k}" in buttons(r) for k in ("large", "flexi", "mid", "small", "debt", "gold"))
    assert (await repo.get_or_create(4242)).plan["large"] == 10500.0

    # this month's split: short plain-English reasons, one block per part, nothing technical
    r = await s.press("plan:open")
    t = texts(r)
    assert "Your plan: ₹25,000 a month" in t and "Nifty 50 / large cap" in t and "(P/E 21)" in t
    assert "Takes up the difference so your total stays ₹25,000" in t and "plan:menu" in buttons(r)
    assert "percentile" not in t and "52-week" not in t.replace("near its 52-week low", "")  # jargon stays out
    assert t.count(chr(10) + chr(10)) >= 6  # a blank line between every block
    # gaps to what you actually run: only the one flexi SIP exists
    assert "Your SIPs today:* ₹5,000 of ₹25,000" in t and "⚠️ No SIP yet." in t and "short." in t
    # a "pick a fund" button for every part that is short and has a shortlist (debt has none yet)
    assert all(f"find:run:{k}" in buttons(r) for k in ("nifty50", "gold", "debt"))

    # edit one part: bad input is re-asked, good input is saved, others untouched
    r = await s.press("plan:edit:gold")
    assert "Gold" in texts(r) and "now ₹2,500" in texts(r) and "wiz_plan:keep" in buttons(r)
    r = await s.say("lots")
    assert "rupee amount" in texts(r)
    r = await s.say("3k")
    assert "Plan saved" in texts(r) and "Gold: ₹3,000" in texts(r)
    plan = (await repo.get_or_create(4242)).plan
    assert plan["gold"] == 3000.0 and plan["large"] == 10500.0

    # re-enter all: keep some, type others
    r = await s.press("plan:enter")
    assert "1 of 6" in texts(r) and "Nifty 50 / large cap" in texts(r)
    await s.press("wiz_plan:keep")            # large stays 10,500
    await s.say("6000")                       # flexi
    await s.say("2000")                       # mid
    await s.say("0")                          # small
    await s.say("4k")                         # debt
    r = await s.press("wiz_plan:keep")        # gold stays 3,000
    assert "Plan saved" in texts(r) and "₹25,500 a month" in texts(r)
    plan = (await repo.get_or_create(4242)).plan
    assert plan == {"large": 10500.0, "flexi": 6000.0, "mid": 2000.0, "small": 0.0, "debt": 4000.0, "gold": 3000.0}

    # resetting a plan the user typed in asks first
    r = await s.press("plan:default")
    assert "Replace your plan" in texts(r) and "plan:defaultyes" in buttons(r)
    assert (await repo.get_or_create(4242)).plan["flexi"] == 6000.0
    r = await s.press("plan:defaultyes")
    assert (await repo.get_or_create(4242)).plan["flexi"] == 5500.0
    await s.close()


@pytest.mark.asyncio
async def test_plan_cancel_midway_keeps_the_old_plan_and_advisor_links_to_plan(monkeypatch):
    await seed_advisor_world(monkeypatch)
    repo = BotStateRepository(db_manager.db)
    s = BotSession()
    await s.press("plan:default")
    await s.press("plan:enter")
    await s.say("99999")
    r = await s.say("/cancel")
    assert "Cancelled" in texts(r)
    assert (await repo.get_or_create(4242)).plan["large"] == 10500.0  # nothing half-saved
    r = await s.say("/advisor")
    assert "plan:open" in buttons(r)
    r = await s.press("menu:more")
    assert "plan:open" in buttons(r)
    await s.close()


@pytest.mark.asyncio
async def test_advisor_holds_back_when_the_index_is_at_its_high_and_gold_waits_for_a_high_price(monkeypatch):
    from backend.app.services.advisor_service import AdvisorService

    inst, sip, svc = await seed_advisor_world(monkeypatch)

    async def at_the_high(self, symbol):
        return 0.5

    monkeypatch.setattr(AdvisorService, "drawdown_pct", at_the_high)
    s = BotSession()
    r = await s.say("/advisor")
    t = texts(r)
    assert "Keep ₹5,000" in t and "at its 52-week high" in t and "holding back one step" in t

    # the plan applies the same brake: cheap P/E but at its high -> large cap and flexi stay as planned
    await s.press("plan:default")
    r = await s.press("plan:open")
    t = texts(r)
    assert "Nifty 50 / large cap*: keep ₹10,500" in t and "Flexi cap*: keep ₹5,500" in t
    await s.close()


@pytest.mark.asyncio
async def test_plan_gold_is_not_trimmed_when_price_is_not_high_and_buys_near_the_low(monkeypatch):
    import re

    from backend.app.services.advisor_service import AdvisorService

    await seed_advisor_world(monkeypatch)

    async def mostly_gold(self):  # you hold 60% gold, against a 10% target in the default plan
        values = {"equity": 40.0, "gold": 60.0, "other": 0.0}
        return values, values

    async def mid_range(self, symbol):
        return 0.5

    async def near_the_low(self, symbol):
        return 0.05

    monkeypatch.setattr(AdvisorService, "portfolio_mix", mostly_gold)
    s = BotSession()
    await s.press("plan:default")

    monkeypatch.setattr(AdvisorService, "range_position", mid_range)
    t = texts(await s.press("plan:open"))
    assert "Gold*: keep ₹2,500" in t and "price isn't high" in t  # overweight, but no selling at a mid-range price

    monkeypatch.setattr(AdvisorService, "range_position", near_the_low)
    t = texts(await s.press("plan:open"))
    assert "Gold is near its 52-week low, so a bit more this month" in t
    m = re.search(r"Gold\*: ₹2,500 → \*₹([\d,]+)\*", t)
    assert m and int(m.group(1).replace(",", "")) > 2500  # leans towards buying
    await s.close()


@pytest.mark.asyncio
async def test_find_debt_funds_list_and_outage(monkeypatch):
    from backend.app.analysis.debt_screener import build_result
    from backend.app.services.debt_screener_service import DebtScreenerService

    def f(name, c3, c1, fall):
        return {"name": name, "cagr3": c3, "cagr1": c1, "max_fall": fall}

    result = build_result({
        "liquid": [f("Edelweiss Liquid Fund - Direct Plan - Growth", 6.96, 6.59, 0.01),
                   f("Tata Liquid Fund - Direct Plan - Growth Option", 6.91, 6.55, 0.01)],
        "short": [f("ICICI Prudential Short Term Fund - Direct Plan - Growth", 7.48, 4.97, 0.64)],
    })

    async def ok(self):
        return result

    monkeypatch.setattr(DebtScreenerService, "screen", ok)
    s = BotSession()
    r = await s.say("/find")
    assert "find:run:debt" in buttons(r)
    r = await s.press("find:run:debt")
    t = texts(r)
    assert "Debt funds" in t and "Liquid" in t and "Edelweiss Liquid Fund" in t and "3Y 7.0% a year" in t
    assert "Short duration" in t and "ICICI Prudential Short Term Fund" in t and "Money market" not in t  # empty kinds hidden
    assert "Direct Plan" not in t and "find:chk" not in str(buttons(r)) and "find:menu" in buttons(r)  # tidy names, no stray buttons

    async def boom(self):
        raise RuntimeError("MFapi down")

    monkeypatch.setattr(DebtScreenerService, "screen", boom)
    r = await s.press("find:run:debt")
    assert "Couldn't load debt funds" in texts(r)
    await s.close()


@pytest.mark.asyncio
async def test_find_debt_shows_progress_while_the_list_is_still_being_gathered(monkeypatch):
    from backend.app.services.debt_screener_service import DebtPending, DebtScreenerService

    async def pending(self, budget_seconds=35.0):
        raise DebtPending(36, 80)

    monkeypatch.setattr(DebtScreenerService, "screen", pending)
    s = BotSession()
    r = await s.press("find:run:debt")
    assert "Still gathering" in texts(r) and "36 of 80" in texts(r) and "find:run:debt" in buttons(r)
    await s.close()
