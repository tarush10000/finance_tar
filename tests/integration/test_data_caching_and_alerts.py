"""Integration tests for MongoDB-first caching, provider fallback, alert state machine, API, charts, and reports."""

from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from backend.app.alerts.engine import AlertEngine
from backend.app.data_sources.base import ProviderError
from backend.app.database.connection import InMemoryDatabase
from backend.app.database.repositories import InstrumentRepository
from backend.app.ingestion.data_service import MarketDataService
from backend.app.main import app
from backend.app.models.schemas import (
    AlertRepeatMode,
    AlertRule,
    AlertRuleType,
    DailyPrice,
    DataFreshness,
    Instrument,
    InstrumentType,
    MarketQuote,
)
from telegram_bot.charts.generator import render_price_chart, render_technical_chart
from telegram_bot.reports.exporter import export_holdings_csv, export_portfolio_pdf


class FakeFyersProvider:
    name = "fyers"

    def __init__(self, fail: bool = False) -> None:
        self.hist_calls = 0
        self.quote_calls = 0
        self.fail = fail

    async def get_quote(self, instrument: Instrument) -> MarketQuote:
        self.quote_calls += 1
        if self.fail:
            raise ProviderError("Simulated outage")
        return MarketQuote(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            price=1500.0,
            prev_close=1470.0,
            change=30.0,
            change_pct=2.04,
            source=self.name,
            freshness=DataFreshness.LAST_CLOSE,
        )

    async def get_historical(
        self, instrument: Instrument, start_date: str, end_date: str
    ) -> List[DailyPrice]:
        self.hist_calls += 1
        if self.fail:
            raise ProviderError("Simulated outage")
        return [
            DailyPrice(
                instrument_id=instrument.id,
                date="2026-11-25",
                open=1440.0,
                high=1460.0,
                low=1430.0,
                close=1450.0,
                volume=100000,
                source=self.name,
            ),
            DailyPrice(
                instrument_id=instrument.id,
                date="2026-11-26",
                open=1450.0,
                high=1480.0,
                low=1445.0,
                close=1470.0,
                volume=120000,
                source=self.name,
            ),
            DailyPrice(
                instrument_id=instrument.id,
                date="2026-11-27",
                open=1470.0,
                high=1510.0,
                low=1465.0,
                close=1500.0,
                volume=130000,
                source=self.name,
            ),
        ]

    async def get_instruments(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        return []


@pytest.mark.asyncio
async def test_repeated_historical_request_uses_db_not_provider():
    db = InMemoryDatabase()
    fake_fyers = FakeFyersProvider()
    svc = MarketDataService(db, fyers_provider=fake_fyers)  # type: ignore[arg-type]

    stock = Instrument(
        _id="stock_nse_reliance",
        type=InstrumentType.STOCK,
        symbol="RELIANCE",
        exchange="NSE",
        company_name="Reliance Industries",
    )
    await InstrumentRepository(db).upsert(stock)

    # First fetch hits provider
    recs1, fresh1, _ = await svc.get_historical_prices(stock, "2026-11-25", "2026-11-27")
    assert len(recs1) == 3
    assert fake_fyers.hist_calls == 1
    assert fresh1 == DataFreshness.LAST_CLOSE

    # Second fetch for exact same range must use DB only (hist_calls stays 1)
    recs2, fresh2, _ = await svc.get_historical_prices(stock, "2026-11-25", "2026-11-27")
    assert len(recs2) == 3
    assert fake_fyers.hist_calls == 1


@pytest.mark.asyncio
async def test_provider_unavailable_serves_stale_cached_data():
    db = InMemoryDatabase()
    fake_fyers = FakeFyersProvider()
    svc = MarketDataService(db, fyers_provider=fake_fyers)  # type: ignore[arg-type]
    stock = Instrument(
        _id="stock_nse_tcs",
        type=InstrumentType.STOCK,
        symbol="TCS",
        exchange="NSE",
        company_name="Tata Consultancy Services",
    )
    await InstrumentRepository(db).upsert(stock)
    await svc.get_historical_prices(stock, "2026-11-25", "2026-11-27")

    # Simulate provider outage
    fake_fyers.fail = True
    svc.quote_cache.invalidate()
    quote = await svc.get_latest_quote(stock)
    assert quote.freshness == DataFreshness.STALE
    assert quote.price == 1500.0


@pytest.mark.asyncio
async def test_alert_state_machine_suppresses_duplicates():
    db = InMemoryDatabase()
    fake_fyers = FakeFyersProvider()
    svc = MarketDataService(db, fyers_provider=fake_fyers)  # type: ignore[arg-type]
    stock = Instrument(
        _id="stock_nse_reliance",
        type=InstrumentType.STOCK,
        symbol="RELIANCE",
        exchange="NSE",
        company_name="Reliance Industries",
    )
    await InstrumentRepository(db).upsert(stock)

    engine = AlertEngine(db, data_service=svc)
    rule = AlertRule(
        rule_id="rule_1",
        instrument_id=stock.id,
        rule_type=AlertRuleType.PRICE_ABOVE,
        threshold=1480.0,
        repeat_mode=AlertRepeatMode.COOLDOWN,
        cooldown_hours=24,
        chat_id=12345,
    )
    await engine.alerts.upsert_rule(rule)

    # First evaluation triggers one event
    events1 = await engine.evaluate_all_active()
    assert len(events1) == 1

    # Immediate re-evaluation while condition remains true suppresses duplicate
    events2 = await engine.evaluate_all_active()
    assert len(events2) == 0


def test_fastapi_health_endpoint():
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"


def test_charts_and_reports_generation():
    dates = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    closes = [100.0, 102.0, 101.0, 105.0, 107.0]
    png1 = render_price_chart("RELIANCE", dates, closes, "1M", "LAST_CLOSE")
    assert png1.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"

    png2 = render_technical_chart("RELIANCE", dates, closes, "1M", "LAST_CLOSE")
    assert png2.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"

    summary = {
        "as_of": "2026-11-27",
        "data_status": "LAST_CLOSE",
        "current_value": 150000.0,
        "net_invested": 120000.0,
        "unrealized_pnl": 30000.0,
        "realized_pnl": 0.0,
        "return_pct": 25.0,
        "xirr_pct": 18.5,
        "stocks_allocation_pct": 60.0,
        "funds_allocation_pct": 40.0,
        "holdings": [
            {
                "instrument_id": "stock_nse_reliance",
                "type": "stock",
                "symbol": "RELIANCE",
                "name": "Reliance Industries",
                "units": 10.0,
                "avg_cost": 1200.0,
                "ltp": 1500.0,
                "invested": 12000.0,
                "current_value": 15000.0,
                "unrealized_pnl": 3000.0,
                "return_pct": 25.0,
                "freshness": "LAST_CLOSE",
            }
        ],
    }
    csv_buf = export_holdings_csv(summary)
    assert b"RELIANCE" in csv_buf.getvalue()

    pdf_buf = export_portfolio_pdf(summary)
    assert pdf_buf.getvalue()[:4] == b"%PDF"
