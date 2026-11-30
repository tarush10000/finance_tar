"""Offline end-to-end tests of the Telegram bot wizards/commands (fake Yahoo + MFapi, in-memory DB)."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from harness import BotSession, buttons, texts  # noqa: E402

from backend.app.data_sources.mfapi_provider import MfapiProvider  # noqa: E402
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider, to_yahoo_symbol  # noqa: E402
from backend.app.database.connection import InMemoryDatabase, db_manager  # noqa: E402

KNOWN_STOCKS = {"TCS.NS": "Tata Consultancy Services", "INFY.NS": "Infosys Limited"}


@pytest.fixture(autouse=True)
def fake_providers(monkeypatch):
    db_manager.db = InMemoryDatabase()
    db_manager.is_memory_fallback = True

    def quote(self, symbol):
        return {"price": 110.0, "prev_close": 100.0, "open": 101.0, "high": 111.0, "low": 99.0, "volume": 10}

    def history(self, symbol, start, end):
        d, rows, p = date.fromisoformat(start), [], 100.0
        while d <= date.fromisoformat(end):
            if d.weekday() < 5:
                p += 0.1
                rows.append({"date": d.isoformat(), "open": p, "high": p + 1, "low": p - 1, "close": p, "volume": 5, "adj": p})
            d += timedelta(days=1)
        return rows

    def info(self, symbol):
        return {"symbol": symbol, "name": KNOWN_STOCKS[symbol]} if symbol in KNOWN_STOCKS else None

    def search(self, q):
        return [{"symbol": "INFY.NS", "name": "Infosys Limited", "exchange": "NSE"}]

    monkeypatch.setattr(YahooFinanceProvider, "_quote_sync", quote)
    monkeypatch.setattr(YahooFinanceProvider, "_history_sync", history)
    monkeypatch.setattr(YahooFinanceProvider, "_info_sync", info)
    monkeypatch.setattr(YahooFinanceProvider, "_search_sync", search)

    async def meta(self, code):
        return {"scheme_name": "Test Flexi Cap Fund - Direct Plan - Growth", "fund_house": "Test AMC"} if code == "119551" else {}

    async def mf_quote(self, inst):
        from backend.app.models.schemas import DataFreshness, MarketQuote

        return MarketQuote(instrument_id=inst.id, symbol=inst.symbol, price=50.0, source="mfapi", freshness=DataFreshness.LAST_CLOSE)

    async def mf_hist(self, inst, start, end):
        from backend.app.models.schemas import FundNav

        d, out = date.fromisoformat(start), []
        while d <= date.fromisoformat(end):
            out.append(FundNav(instrument_id=inst.id, date=d.isoformat(), nav=50.0 + d.day / 10, source="mfapi"))
            d += timedelta(days=1)
        return out

    async def mf_search(self, q):
        return [{"scheme_code": "119551", "scheme_name": "Test Flexi Cap Fund - Direct Plan - Growth", "plan": "Direct", "option": "Growth"}]

    async def latest(self, code):
        return {"meta": await meta(self, code), "nav": 50.0}

    monkeypatch.setattr(MfapiProvider, "get_scheme_latest", latest)
    monkeypatch.setattr(MfapiProvider, "get_scheme_meta", meta)
    monkeypatch.setattr(MfapiProvider, "get_quote", mf_quote)
    monkeypatch.setattr(MfapiProvider, "get_historical", mf_hist)
    monkeypatch.setattr(MfapiProvider, "get_instruments", mf_search)


def test_yahoo_symbol_mapping():
    assert to_yahoo_symbol("tcs") == "TCS.NS"
    assert to_yahoo_symbol("RELIANCE", "BSE") == "RELIANCE.BO"
    assert to_yahoo_symbol("^NSEI") == "^NSEI"
    assert to_yahoo_symbol("INFY.NS") == "INFY.NS"


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True], ids=["polling", "webhook-fresh-app-per-update"])
async def test_add_stock_and_sell(webhook):
    s = BotSession(webhook_mode=webhook)
    await s.say("/add")
    await s.press("wiz_tx_asset:stock")
    r = await s.say("tcs")
    assert "wiz_tx_type:BUY" in buttons(r)
    await s.press("wiz_tx_type:BUY")
    await s.say("10")
    await s.say("100")
    r = await s.say("2999-01-01")
    assert "doesn't look right" in texts(r)
    await s.say("2026-01-15")
    r = await s.press("wiz_tx_charges:skip")
    assert "check before saving" in texts(r)
    r = await s.press("wiz_tx_confirm:yes")
    assert "Recorded" in texts(r)

    await s.say("/add"); await s.press("wiz_tx_asset:stock"); await s.say("TCS"); await s.press("wiz_tx_type:SELL")
    await s.say("99"); await s.say("120"); await s.say("today"); await s.press("wiz_tx_charges:skip")
    r = await s.press("wiz_tx_confirm:yes")
    assert "Cannot sell" in texts(r)

    r = await s.say("/stocks")
    assert "TCS" in texts(r) and "Qty" in texts(r)
    r = await s.say("/portfolio")
    assert "Worth today: `₹1,100.00`" in texts(r) or "Worth today: `₹1,100" in texts(r)
    await s.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True], ids=["polling", "webhook-fresh-app-per-update"])
async def test_addsip_and_sip_actions(webhook):
    s = BotSession(webhook_mode=webhook)
    await s.say("/addsip")
    r = await s.say("flexi cap")  # name search -> pick list
    pick = [b for b in buttons(r) if b.startswith("wiz_pick:mf:")]
    assert pick
    r = await s.press(pick[0])
    assert "instalment amount" in texts(r)
    await s.say("5000")
    await s.press("wiz_sip_freq:MONTHLY")
    r = await s.say("0")
    assert "between 1 and 28" in texts(r)
    r = await s.say("5")
    assert "Review SIP" in texts(r)
    r = await s.press("wiz_sip_confirm:yes")
    assert "created" in texts(r)

    r = await s.say("/sips")
    inst_btn = [b for b in buttons(r) if b.startswith("sip:inst:")][0]
    r = await s.press(inst_btn)
    assert "Recorded" in texts(r)
    r = await s.press(inst_btn.replace("inst", "pause"))
    assert "PAUSED" in texts(r)
    await s.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True], ids=["polling", "webhook-fresh-app-per-update"])
async def test_addalert_and_menu_buttons(webhook):
    s = BotSession(webhook_mode=webhook)
    await s.say("/addalert")
    r = await s.say("INFY")
    assert "wiz_al_cond:price_above" in buttons(r)
    await s.press("wiz_al_cond:price_above")
    r = await s.say("abc")
    assert "valid positive" in texts(r)
    await s.say("1800")
    await s.press("wiz_al_freq:DAILY_CLOSE")
    r = await s.press("wiz_al_rep:ONCE")
    assert "created" in texts(r)
    r = await s.say("/alerts")
    assert "goes above" in texts(r)
    for nav in ("nav:home", "nav:portfolio", "nav:sips", "nav:watchlist", "nav:alerts", "nav:settings", "nav:reports"):
        r = await s.press(nav)
        assert r[-1]["method"] == "editMessageText", nav
    await s.close()


@pytest.mark.asyncio
async def test_cancel_and_unknown_symbol():
    s = BotSession()
    await s.say("/add")
    await s.press("wiz_tx_asset:stock")
    r = await s.say("NOSUCHTICKER")
    assert "No NSE/BSE stock" in texts(r) or "wiz_pick" in " ".join(buttons(r))
    r = await s.say("/cancel")
    assert "Cancelled" in texts(r)
    r = await s.say("/cancel")
    assert "Nothing to cancel" in texts(r)
    await s.close()


# ---------------------------------------------------------------------------
# Zerodha
# ---------------------------------------------------------------------------

import hashlib  # noqa: E402

import httpx  # noqa: E402

from backend.app.config import get_settings  # noqa: E402
from backend.app.data_sources.zerodha_client import (  # noqa: E402
    ZerodhaClient,
    ZerodhaSessionExpired,
    extract_request_token,
)


def test_extract_request_token():
    url = "https://127.0.0.1/?type=login&status=success&request_token=abc123&action=login"
    assert extract_request_token(url) == "abc123"
    assert extract_request_token("  abc123 ") == "abc123"


@pytest.mark.asyncio
async def test_zerodha_client_login_and_expiry():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/session/token":
            body = dict(x.split("=") for x in request.content.decode().split("&"))
            seen["checksum"] = body["checksum"]
            return httpx.Response(200, json={"status": "success", "data": {"access_token": "tok", "user_name": "Z"}})
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(403, json={"status": "error", "error_type": "TokenException", "message": "expired"})

    c = ZerodhaClient("key", "secret", transport=httpx.MockTransport(handler))
    data = await c.exchange_request_token("rt")
    assert data["access_token"] == "tok"
    assert seen["checksum"] == hashlib.sha256(b"keyrtsecret").hexdigest()
    with pytest.raises(ZerodhaSessionExpired):
        await c.holdings()
    assert seen["auth"] == "token key:tok"


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True], ids=["polling", "webhook-fresh-app-per-update"])
async def test_zerodha_login_and_sync(monkeypatch, webhook):
    monkeypatch.setenv("ZERODHA_API_KEY", "key")
    monkeypatch.setenv("ZERODHA_API_SECRET", "secret")
    get_settings.cache_clear()

    async def exchange(self, rt):
        assert rt == "RT1"
        return {"access_token": "tok", "user_name": "Tester"}

    async def holdings(self):
        assert self.access_token == "tok"
        return [
            {"tradingsymbol": "TCS", "exchange": "NSE", "quantity": 4, "t1_quantity": 1, "average_price": 90.0, "last_price": 110.0},
            {"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 0, "t1_quantity": 0, "average_price": 1, "last_price": 1},
            {"tradingsymbol": "NOSUCH", "exchange": "NSE", "quantity": 3, "t1_quantity": 0, "average_price": 5, "last_price": 5},
        ]

    async def mf_holdings(self):
        return [{"fund": "Test Flexi Cap Fund - Direct Plan - Growth", "quantity": 20.5, "average_price": 40.0, "last_price": 50.0}]

    sips = [
        {"sip_id": "1111", "fund": "Test Flexi Cap Fund - Direct Plan - Growth", "tradingsymbol": "INF0TEST",
         "instalment_amount": 5000, "frequency": "monthly", "instalment_day": 7, "status": "ACTIVE",
         "completed_instalments": 14, "next_instalment": "2026-12-07", "created": "2025-10-07 10:00:00"},
    ]

    async def mf_sips(self):
        return sips

    monkeypatch.setattr(ZerodhaClient, "exchange_request_token", exchange)
    monkeypatch.setattr(ZerodhaClient, "holdings", holdings)
    monkeypatch.setattr(ZerodhaClient, "mf_holdings", mf_holdings)
    monkeypatch.setattr(ZerodhaClient, "mf_sips", mf_sips)

    s = BotSession(webhook_mode=webhook)
    r = await s.say("/zsync")
    assert "/zerodha" in texts(r)  # not logged in yet
    r = await s.say("/zerodha")
    assert "api_key=key" in str(r[-1]["reply_markup"])  # login link is a button (URLs with _ break Markdown)
    r = await s.say("/zlogin https://127.0.0.1/?status=success&request_token=RT1")
    assert "Logged in" in texts(r)
    r = await s.say("/zsync")
    t = texts(r)
    assert "sync complete" in t and "TCS" in t and "NOSUCH" in t
    r = await s.say("/stocks")
    assert "Qty: `5`" in texts(r) and "Avg: `₹90.00`" in texts(r)
    assert "SIPs updated" in t and "₹5,000" in t and "Now watching" in t  # SIP imported + holdings auto-watched
    r = await s.say("/funds")
    assert "Qty: `20.5`" in texts(r)
    r = await s.say("/sips")
    st = texts(r)
    assert "₹5,000 monthly on day 7" in st and "Next instalment: 2026-12-07" in st and "worth ₹1,025" in st
    assert not any(b.startswith(("sip:pause", "sip:cancel", "sip:inst")) for b in buttons(r))  # managed on Coin
    assert any(b.startswith("fund:score:") for b in buttons(r))
    r = await s.say("/watchlist")
    assert "TCS" in texts(r)
    r = await s.say("/zsync")  # idempotent: nothing to adjust the second time
    assert "Already in sync: `2`" in texts(r) and "SIPs updated" not in texts(r)
    sips[0]["instalment_amount"] = 7500  # raise the SIP on Coin
    r = await s.say("/zsync")
    assert "SIPs updated" in texts(r) and "₹7,500" in texts(r)
    await s.close()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_zerodha_callback_endpoint(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from backend.app.main import app
    from backend.app.services.zerodha_sync import ZerodhaSessionRepository

    monkeypatch.setenv("ZERODHA_API_KEY", "key")
    monkeypatch.setenv("ZERODHA_API_SECRET", "secret")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("telegram_api_key", "")
    get_settings.cache_clear()

    async def exchange(self, rt):
        if rt != "GOOD":
            from backend.app.data_sources.zerodha_client import ZerodhaError

            raise ZerodhaError("Invalid token")
        return {"access_token": "tok", "user_name": "T"}

    monkeypatch.setattr(ZerodhaClient, "exchange_request_token", exchange)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        bad = await c.get("/api/v1/zerodha/callback", params={"request_token": "BAD", "status": "success"})
        assert bad.status_code == 400 and "failed" in bad.text
        ok = await c.get("/api/v1/zerodha/callback", params={"request_token": "GOOD", "status": "success"})
        assert ok.status_code == 200 and "connected" in ok.text
    sess = await ZerodhaSessionRepository(db_manager.db).get()
    assert sess["access_token"] == "tok"
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_zerodha_mf_picks_growth_by_isin_and_removes_stale(monkeypatch):
    """Growth vs IDCW variants share a name; ISIN must decide. Earlier wrong matches get cleaned up."""
    from decimal import Decimal

    from backend.app.database.repositories import HoldingRepository
    from backend.app.models.schemas import TransactionType
    from backend.app.services.instrument_resolver import InstrumentResolver
    from backend.app.services.portfolio_service import PortfolioService
    from backend.app.services.zerodha_sync import ZerodhaSync

    schemes = {
        "1": ("HDFC Flexi Cap Fund - Direct Plan - IDCW Option", "ISIN_IDCW", 97.0),
        "2": ("HDFC Flexi Cap Fund - Direct Plan - Growth Option", "ISIN_GROWTH", 2400.0),
    }

    async def search(self, q):
        return [{"scheme_code": c, "scheme_name": v[0], "plan": "Direct", "option": None} for c, v in schemes.items()]

    async def latest(self, code):
        n, isin, nav = schemes[code]
        return {"meta": {"scheme_name": n, "isin_growth": isin if "Growth" in n else "other"}, "nav": nav}

    async def meta(self, code):
        return (await latest(self, code))["meta"]

    monkeypatch.setattr(MfapiProvider, "get_instruments", search)
    monkeypatch.setattr(MfapiProvider, "get_scheme_latest", latest)
    monkeypatch.setattr(MfapiProvider, "get_scheme_meta", meta)

    db = db_manager.db
    resolver = InstrumentResolver(db)
    svc = PortfolioService(db)
    # stale position from an earlier buggy sync: the IDCW variant
    wrong = await resolver.ensure_fund("1")
    await svc.record_transaction(wrong.id, TransactionType.BUY, "2026-11-01", Decimal("0.6"), Decimal("2429"), source="zerodha_sync")

    class FakeClient:
        async def holdings(self):
            return []

        async def mf_sips(self):
            return []

        async def mf_holdings(self):
            return [{"fund": "HDFC Flexi Cap Fund - Direct Plan", "tradingsymbol": "ISIN_GROWTH",
                     "quantity": 0.6, "average_price": 2430.0, "last_price": 2410.0}]

    report = await ZerodhaSync(db, FakeClient(), resolver).sync()  # type: ignore[arg-type]
    holds = {h.instrument_id: h for h in await HoldingRepository(db).list_all()}
    assert Decimal(holds["mf_2"].total_units) == Decimal("0.6")
    assert Decimal(holds["mf_2"].avg_cost) == Decimal("2430.0000")
    assert Decimal(holds["mf_1"].total_units) == 0
    assert report["removed"]


@pytest.mark.asyncio
async def test_beginner_friendly_flows():
    s = BotSession()
    r = await s.say("/start")
    assert "Getting started" in texts(r) and "menu:zsync" in buttons(r) and "menu:more" in buttons(r)
    assert len(buttons(r)) <= 6  # streamlined home screen
    r = await s.press("menu:more")
    assert "menu:add" in buttons(r) and "learn:menu" in buttons(r)
    r = await s.say("/help")
    assert "What can I do" in texts(r) and "/learn" in texts(r)
    r = await s.say("/learn")
    assert "learn:xirr" in buttons(r)
    r = await s.press("learn:xirr")
    assert "yearly return" in texts(r).lower()
    r = await s.say("/portfolio")
    assert "Nothing here yet" in texts(r)

    # add via the menu button, using one-tap "today" price and date
    r = await s.press("menu:add")
    assert "wiz_tx_asset:stock" in buttons(r)
    await s.press("wiz_tx_asset:stock"); await s.say("tcs"); await s.press("wiz_tx_type:BUY")
    r = await s.say("10")
    assert "wiz_tx_price:latest" in buttons(r)
    r = await s.press("wiz_tx_price:latest")
    assert "wiz_tx_date:today" in buttons(r)
    r = await s.press("wiz_tx_date:today")
    assert "wiz_tx_charges:skip" in buttons(r)
    await s.press("wiz_tx_charges:skip")
    r = await s.press("wiz_tx_confirm:yes")
    assert "Recorded" in texts(r)

    r = await s.say("/portfolio")
    t = texts(r)
    assert "at a glance" in t and "You've put in" in t and ("Gain" in t or "Loss" in t)

    r = await s.say("/price TCS")
    assert "You own" in texts(r) and "Advanced indicators" not in texts(r)
    adv = [b for b in buttons(r) if b.startswith("asset:adv:")][0]
    r = await s.press(adv)
    assert "Advanced indicators" in texts(r)
    await s.close()


@pytest.mark.asyncio
async def test_reset_clears_everything():
    s = BotSession()
    await s.say("/add"); await s.press("wiz_tx_asset:stock"); await s.say("tcs"); await s.press("wiz_tx_type:BUY")
    await s.say("10"); await s.say("100"); await s.say("today"); await s.press("wiz_tx_charges:skip")
    await s.press("wiz_tx_confirm:yes")
    assert "Worth today" in texts(await s.say("/portfolio"))
    r = await s.say("/reset")
    assert "reset:confirm" in buttons(r)
    r = await s.press("reset:confirm")
    assert "starting fresh" in texts(r)
    assert "Nothing here yet" in texts(await s.say("/portfolio"))
    await s.close()


@pytest.mark.asyncio
async def test_fund_scorecard_command_and_buttons(monkeypatch):
    from backend.app.data_sources.amfi_ter import AmfiTerProvider

    async def ter(self, fund_house, scheme_name):
        assert fund_house == "Test AMC"
        return {"direct_ter": 0.7, "regular_ter": 1.4, "date": "2026-11-26", "name": "Test Flexi Cap Fund", "category": "x"}

    async def no_meta(self, code):  # category/plan come from the name; give the fund an equity category
        return {"scheme_name": "Test Flexi Cap Fund - Direct Plan - Growth", "fund_house": "Test AMC",
                "scheme_category": "Equity Scheme - Flexi Cap Fund"} if code == "119551" else {}

    monkeypatch.setattr(AmfiTerProvider, "lookup", ter)
    monkeypatch.setattr(MfapiProvider, "get_scheme_meta", no_meta)

    s = BotSession()
    r = await s.say("/fund")
    assert "Usage" in texts(r)
    r = await s.say("/fund test flexi cap")
    t = texts(r)
    assert "Test Flexi Cap Fund" in t and "Cost" in t and "0.70% a year in the Direct plan" in t
    assert "Plan" in t and "Past returns don't guarantee" in t
    assert "chart:nav:mf_119551:5Y" in buttons(r)  # follow-up 5Y chart button
    r = await s.say("/fund 119551")  # scheme codes work too
    assert "Test Flexi Cap Fund" in texts(r)

    # the same card is reachable from the fund's detail screen
    r = await s.say("/price test flexi")
    assert "fund:score:mf_119551" in buttons(r)
    r = await s.press("fund:score:mf_119551")
    assert "Cost" in texts(r)

    # stocks get a helpful redirect instead of a scorecard
    r = await s.say("/price tcs")
    assert not any(b.startswith("fund:score:") for b in buttons(r))
    from backend.app.database.repositories import InstrumentRepository

    tcs = (await InstrumentRepository(db_manager.db).find_by_symbol_or_code("TCS"))[0]
    r = await s.press(f"fund:score:{tcs.id}")
    assert "mutual funds" in texts(r)
    await s.close()

    async def nothing(self, q):
        return []

    monkeypatch.setattr(MfapiProvider, "get_instruments", nothing)
    r = await BotSession().say("/fund zzzz nothing")
    assert "Couldn't find a mutual fund" in texts(r)
