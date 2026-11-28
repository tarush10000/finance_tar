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
    assert "Invalid date" in texts(r)
    await s.say("2026-01-15")
    r = await s.press("wiz_tx_charges:skip")
    assert "Review Transaction" in texts(r)
    r = await s.press("wiz_tx_confirm:yes")
    assert "Recorded" in texts(r)

    await s.say("/add"); await s.press("wiz_tx_asset:stock"); await s.say("TCS"); await s.press("wiz_tx_type:SELL")
    await s.say("99"); await s.say("120"); await s.say("today"); await s.press("wiz_tx_charges:skip")
    r = await s.press("wiz_tx_confirm:yes")
    assert "Cannot sell" in texts(r)

    r = await s.say("/stocks")
    assert "TCS" in texts(r) and "Qty" in texts(r)
    r = await s.say("/portfolio")
    assert "Current value: `₹1,100.00`" in texts(r)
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
    assert "price_above" in texts(r)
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
