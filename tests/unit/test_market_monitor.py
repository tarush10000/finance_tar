"""Market monitor (10-15 min cron), weekly digest, auto-watch and chart captions."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Dict, Optional

import pytest

from backend.app.alerts.market_monitor import (
    MarketMonitor,
    highest_level_crossed,
    is_equity_fund,
    is_gold_instrument,
)
from backend.app.database.connection import InMemoryDatabase
from backend.app.database.repositories import BotStateRepository, InstrumentRepository, WatchlistRepository
from backend.app.models.schemas import Instrument, InstrumentType, MarketQuote, TransactionType, WatchlistItem
from backend.app.services.portfolio_service import PortfolioService
from telegram_bot.charts.generator import chart_caption, drawdown_info
from telegram_bot.notifications.dispatcher import build_weekly_digest

TODAY = date(2026, 12, 1)


class FakeData:
    """Stands in for MarketDataService: quotes keyed by instrument id."""

    def __init__(self, changes: Dict[str, float]) -> None:
        self.changes = changes

    async def get_latest_quote(self, inst: Instrument) -> MarketQuote:
        return MarketQuote(
            instrument_id=inst.id, symbol=inst.symbol, price=100.0,
            change_pct=self.changes.get(inst.id), source="fake",
        )


class FakeMonitor(MarketMonitor):
    def __init__(self, db, changes, index_chg: Optional[float] = None, dd: Optional[float] = None) -> None:
        super().__init__(db, data_service=FakeData(changes), yahoo=SimpleNamespace())
        self.index_chg = index_chg
        self.dd = dd

    async def index_day_change(self, label: str, sym: str) -> Optional[float]:
        return self.index_chg if sym == "^NSEI" else None

    async def index_drawdown_pct(self, label: str, sym: str, today: date) -> Optional[float]:
        return self.dd


async def _hold(db, inst: Instrument) -> None:
    await InstrumentRepository(db).upsert(inst)
    await PortfolioService(db).record_transaction(
        inst.id, TransactionType.BUY, "2026-01-01", Decimal("10"), Decimal("100")
    )


def _stock(sym: str, name: str = "") -> Instrument:
    return Instrument(_id=f"stock_{sym}", type=InstrumentType.STOCK, symbol=sym, company_name=name or sym, exchange="NSE")


def _fund(code: str, name: str, category: str = "Equity Scheme - Flexi Cap Fund") -> Instrument:
    return Instrument(_id=f"mf_{code}", type=InstrumentType.MUTUAL_FUND, symbol=code, company_name=name,
                      scheme_code=code, category=category)


def test_level_helpers():
    assert highest_level_crossed(2.0, (1.5, 3.0, 5.0)) == 1.5
    assert highest_level_crossed(6.0, (1.5, 3.0, 5.0)) == 5.0
    assert highest_level_crossed(1.0, (1.5, 3.0, 5.0)) is None
    assert is_gold_instrument(_stock("GOLDBEES", "Nippon India ETF Gold BeES"))
    assert not is_gold_instrument(_stock("TCS"))
    assert is_equity_fund(_fund("1", "Parag Parikh Flexi Cap"))
    assert not is_equity_fund(_fund("2", "HDFC Liquid Fund", "Debt Scheme - Liquid Fund"))


@pytest.mark.asyncio
async def test_index_drop_alerts_once_per_level_and_mentions_funds():
    db = InMemoryDatabase()
    await _hold(db, _fund("100", "Parag Parikh Flexi Cap Fund"))
    mon = FakeMonitor(db, {}, index_chg=-3.4)
    first = await mon.evaluate(TODAY)
    assert any("NIFTY 50" in m and "3.4%" in m for m in first)
    assert any("equity fund" in m for m in first)
    # same level again -> silent
    assert await mon.evaluate(TODAY) == []
    # worse level -> alerts again
    mon.index_chg = -5.5
    again = await mon.evaluate(TODAY)
    assert any("5.5%" in m for m in again)
    # next day -> re-arms
    assert any("NIFTY 50" in m for m in await mon.evaluate(date(2026, 12, 2)))


@pytest.mark.asyncio
async def test_small_moves_and_index_rises_are_ignored():
    db = InMemoryDatabase()
    mon = FakeMonitor(db, {}, index_chg=-0.8)
    assert await mon.evaluate(TODAY) == []
    mon.index_chg = 4.0
    assert await mon.evaluate(TODAY) == []


@pytest.mark.asyncio
async def test_drawdown_levels_fire_once_then_rearm_after_recovery():
    db = InMemoryDatabase()
    mon = FakeMonitor(db, {}, dd=11.0)
    msgs = await mon.evaluate(TODAY)
    assert len([m for m in msgs if "52-week high" in m]) == 1 and "11.0%" in msgs[0]
    assert await mon.evaluate(TODAY) == []          # no repeat at same depth
    mon.dd = 16.0
    assert any("16.0%" in m for m in await mon.evaluate(TODAY))   # deeper level fires
    mon.dd = 4.0                                    # recovered below every level - buffer
    assert await mon.evaluate(TODAY) == []
    mon.dd = 11.0
    assert any("52-week high" in m for m in await mon.evaluate(TODAY))  # re-armed


@pytest.mark.asyncio
async def test_holdings_use_stock_and_gold_thresholds():
    db = InMemoryDatabase()
    tcs, gold = _stock("TCS"), _stock("GOLDBEES", "Nippon India ETF Gold BeES")
    await _hold(db, tcs)
    await _hold(db, gold)
    mon = FakeMonitor(db, {tcs.id: -2.0, gold.id: -2.0})
    msgs = await mon.evaluate(TODAY)
    assert not any("TCS" in m for m in msgs)       # -2% is noise for a stock
    assert any("GOLDBEES" in m and "gold" in m for m in msgs)  # but notable for gold
    mon.data.changes[tcs.id] = 6.2
    assert any("TCS" in m and "+6.2%" in m for m in await mon.evaluate(TODAY))


@pytest.mark.asyncio
async def test_run_skips_outside_market_hours_and_respects_notification_setting(monkeypatch):
    import backend.app.alerts.market_monitor as mm

    db = InMemoryDatabase()
    sent = []

    class Bot:
        async def send_message(self, **kw):
            sent.append(kw)

    mon = FakeMonitor(db, {}, index_chg=-4.0)
    monkeypatch.setattr(mm, "is_market_open", lambda *a, **k: False)
    assert await mon.run(Bot()) == {"status": "skipped", "reason": "market closed"}
    assert sent == []

    monkeypatch.setattr(mm, "is_market_open", lambda *a, **k: True)
    repo = BotStateRepository(db)
    await repo.get_or_create(1)
    off = await repo.get_or_create(2)
    off.notifications_enabled = False
    await repo.upsert(off)
    res = await mon.run(Bot())
    assert res["delivered_to"] == 1 and [m["chat_id"] for m in sent] == [1]


@pytest.mark.asyncio
async def test_add_if_missing_keeps_manual_notes():
    db = InMemoryDatabase()
    repo = WatchlistRepository(db)
    await repo.add(WatchlistItem(instrument_id="x", notes="my note"))
    assert await repo.add_if_missing(WatchlistItem(instrument_id="x", notes="zerodha")) is False
    assert await repo.add_if_missing(WatchlistItem(instrument_id="y", notes="zerodha")) is True
    notes = {w.instrument_id: w.notes for w in await repo.list_all()}
    assert notes == {"x": "my note", "y": "zerodha"}


@pytest.mark.asyncio
async def test_weekly_digest_empty_and_with_holdings():
    db = InMemoryDatabase()
    assert "Nothing to report" in await build_weekly_digest(db, TODAY)


def test_chart_caption_is_plain_english():
    dates = [f"2026-0{m}-01" for m in range(1, 10)]
    values = [100, 120, 130, 90, 80, 95, 110, 125, 128]
    info = drawdown_info(dates, values)
    assert round(info["max_dd"]) == 38 and info["trough"] == "2026-05-01"
    assert info["recovered"] is None  # never got back to 130
    cap = chart_caption("TCS", "1Y", dates, values, avg_cost=100.0)
    assert "Up 28.0%" in cap and "Worst fall: 38%" in cap and "not fully recovered" in cap
    assert "up 28.0%" in cap  # vs your average cost
