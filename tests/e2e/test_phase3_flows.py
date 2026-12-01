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
    assert "reach AMFI" in texts(r)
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
