"""Cron endpoints: the status codes a monitor sees, and that the daily summary goes out first and survives a slow tail."""

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from test_bot_flows import fake_providers  # noqa: E402,F401  (autouse fixture: fake providers + in-memory DB)

from backend.app.config import get_settings  # noqa: E402
from backend.app.database.connection import db_manager  # noqa: E402
from backend.app.database.repositories import BotStateRepository  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    from backend.app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "cron_secret", "s3cret")
    monkeypatch.setattr(settings, "backend_api_key", "")
    with TestClient(app) as c:
        yield c


AUTH = {"Authorization": "Bearer s3cret"}


class FakeBot:
    sent = []

    def __init__(self, token=None):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def send_message(self, **kw):
        FakeBot.sent.append(kw)


def with_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "123:TEST", raising=False)
    monkeypatch.setattr(type(get_settings()), "resolved_telegram_token", property(lambda self: "123:TEST"))
    import telegram

    FakeBot.sent = []
    monkeypatch.setattr(telegram, "Bot", FakeBot)


def test_secret_is_required(client):
    assert client.get("/api/v1/cron/market-check").status_code == 401
    assert client.get("/api/v1/cron/nightly", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/cron/status").status_code == 401


def test_market_check_is_204_when_closed_and_200_when_it_ran(client, monkeypatch):
    import backend.app.utils.market_calendar as cal

    with_token(monkeypatch)
    monkeypatch.setattr(cal, "is_market_open", lambda dt=None: False)
    r = client.get("/api/v1/cron/market-check", headers=AUTH)
    assert r.status_code == 204 and r.content == b"" and r.headers["x-skip-reason"] == "market closed"

    monkeypatch.setattr(cal, "is_market_open", lambda dt=None: True)

    async def fake_run(self, bot, force=False):
        return {"status": "ok", "alerts": 0, "delivered_to": 0}

    from backend.app.alerts.market_monitor import MarketMonitor

    monkeypatch.setattr(MarketMonitor, "run", fake_run)
    r = client.get("/api/v1/cron/market-check", headers=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "ok"

    async def boom(self, bot, force=False):
        raise RuntimeError("Yahoo is down")

    monkeypatch.setattr(MarketMonitor, "run", boom)
    r = client.get("/api/v1/cron/market-check", headers=AUTH)  # market open but the check itself failed
    assert r.status_code == 502 and "Yahoo is down" in r.json()["reason"]

    # forced runs ignore market hours
    monkeypatch.setattr(cal, "is_market_open", lambda dt=None: False)
    monkeypatch.setattr(MarketMonitor, "run", fake_run)
    assert client.get("/api/v1/cron/market-check?force=true", headers=AUTH).status_code == 200


def test_missing_telegram_token_is_a_503_not_a_quiet_success(client, monkeypatch):
    import backend.app.utils.market_calendar as cal

    monkeypatch.setattr(type(get_settings()), "resolved_telegram_token", property(lambda self: ""))
    monkeypatch.setattr(cal, "is_market_open", lambda dt=None: True)
    assert client.get("/api/v1/cron/market-check", headers=AUTH).status_code == 503
    assert client.get("/api/v1/cron/daily-summary", headers=AUTH).status_code == 503
    assert client.get("/api/v1/cron/weekly-digest", headers=AUTH).status_code == 503


def test_nightly_skips_with_204_on_a_non_trading_day(client, monkeypatch):
    import backend.app.utils.market_calendar as cal

    monkeypatch.setattr(cal, "is_trading_day", lambda d: False)
    r = client.get("/api/v1/cron/nightly", headers=AUTH)
    assert r.status_code == 204 and r.headers["x-skip-reason"] == "not a trading day"


def stub_nightly(monkeypatch, *, fail=(), slow_upkeep=False):
    """Fake the heavy steps so the route logic (order, codes, time limit) can be tested quickly."""
    import backend.app.api.routes as routes
    import backend.app.utils.market_calendar as cal
    from backend.app.scheduler.jobs import SchedulerManager
    from backend.app.services.advisor_service import AdvisorService
    from backend.app.services.stock_ideas_service import StockIdeasService
    from backend.app.services.valuation_service import ValuationService
    import telegram_bot.notifications.dispatcher as dispatcher

    with_token(monkeypatch)
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    order = []

    def step(name):
        async def run(self=None, *a, **k):
            order.append(name)
            if name in fail:
                raise RuntimeError(f"{name} broke")
            return None
        return run

    for name, attr in (("stocks", "sync_stocks_job"), ("funds", "sync_funds_job"),
                       ("indicators", "update_indicators_job"), ("snapshot", "portfolio_snapshot_job")):
        monkeypatch.setattr(SchedulerManager, attr, step(name))

    async def summary(bot, db):
        order.append("summary")
        if "summary" in fail:
            raise RuntimeError("telegram said no")
        return 1

    monkeypatch.setattr(dispatcher, "send_daily_summary", summary)

    async def hang(self, *a, **k):
        order.append("upkeep")
        await asyncio.sleep(30 if slow_upkeep else 0)
        return 0

    monkeypatch.setattr(ValuationService, "update_latest", hang)
    monkeypatch.setattr(AdvisorService, "warm_scorecards", hang)
    monkeypatch.setattr(StockIdeasService, "refresh_chunk", hang)
    import backend.app.services.debt_screener_service as debt

    async def debt_screen(self, budget_seconds=35.0):
        order.append("debt")
        return {"kinds": []}

    monkeypatch.setattr(debt.DebtScreenerService, "screen", debt_screen)
    return order


def test_nightly_sends_the_summary_before_any_optional_upkeep_and_returns_200(client, monkeypatch):
    order = stub_nightly(monkeypatch)
    r = client.get("/api/v1/cron/nightly", headers={**AUTH, "User-Agent": "vercel-cron/1.0"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["steps"]["summary_sent"] == "1"
    assert order.index("summary") > order.index("snapshot") and order.index("summary") < order.index("upkeep")
    assert order[:4] == ["stocks", "funds", "indicators", "snapshot"]

    status = client.get("/api/v1/cron/status", headers=AUTH).json()
    assert status["runs"][0]["job"] == "nightly" and status["runs"][0]["http_status"] == 200
    assert status["runs"][0]["triggered_by"].startswith("vercel-cron")  # shows whether Vercel's cron really fired


def test_nightly_still_sends_the_summary_when_a_data_step_fails_and_reports_502(client, monkeypatch):
    order = stub_nightly(monkeypatch, fail=("stocks",))
    r = client.get("/api/v1/cron/nightly", headers=AUTH)
    body = r.json()
    assert r.status_code == 502 and body["failed"] == ["stocks"] and "stocks broke" in body["steps"]["stocks"]
    assert "summary" in order  # one broken data source must not cost you the summary

    order = stub_nightly(monkeypatch, fail=("summary",))
    r = client.get("/api/v1/cron/nightly", headers=AUTH)
    assert r.status_code == 502 and r.json()["failed"] == ["summary_sent"]


def test_nightly_answers_before_the_deadline_even_if_optional_upkeep_hangs(client, monkeypatch):
    import backend.app.api.routes as routes

    monkeypatch.setattr(routes, "NIGHTLY_LIMIT_SECONDS", 12)
    order = stub_nightly(monkeypatch, slow_upkeep=True)  # each upkeep step would take 30s
    import time

    t = time.monotonic()
    r = client.get("/api/v1/cron/nightly", headers=AUTH)
    assert time.monotonic() - t < 20  # gave up on the hung step instead of running into Vercel's 60s kill
    assert r.status_code == 200 and "summary" in order  # the required work was done and reported
    steps = r.json()["steps"]
    assert steps["summary_sent"] == "1" and any(v.startswith(("error", "skipped")) for k, v in steps.items() if k in ("valuation", "stock_ideas"))
