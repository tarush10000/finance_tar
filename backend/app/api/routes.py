"""FastAPI REST endpoints for Investment Monitor."""

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from telegram import Update

from backend.app.alerts.engine import AlertEngine
from backend.app.calculations.indicators import compute_indicator_snapshot
from backend.app.config import get_settings
from backend.app.database.connection import db_manager, get_database
from backend.app.database.repositories import (
    AlertRepository,
    InstrumentRepository,
    SyncMetadataRepository,
    TransactionRepository,
    WatchlistRepository,
)
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import (
    AlertFrequency,
    AlertRepeatMode,
    AlertRule,
    AlertRuleType,
    Instrument,
    InstrumentType,
    SipFrequency,
    TransactionType,
    WatchlistItem,
)
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)
router = APIRouter()


async def verify_api_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    expected = get_settings().backend_api_key.strip()
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


class RegisterStockRequest(BaseModel):
    symbol: str
    company_name: str
    exchange: str = "NSE"
    fyers_symbol: Optional[str] = None


class RegisterFundRequest(BaseModel):
    scheme_code: str
    scheme_name: str
    amc: Optional[str] = None
    category: Optional[str] = None
    plan: Optional[str] = None
    option: Optional[str] = None


class CreateTransactionRequest(BaseModel):
    instrument_id: str
    transaction_type: TransactionType
    date: str
    units: Decimal
    price_or_nav: Decimal
    charges: Decimal = Decimal("0")
    taxes: Decimal = Decimal("0")
    notes: Optional[str] = None


class CreateSipRequest(BaseModel):
    instrument_id: str
    amount: Decimal
    frequency: SipFrequency = SipFrequency.MONTHLY
    day_of_month: int = 5
    start_date: str
    end_date: Optional[str] = None
    step_up_percent: float = 0.0


class RecordSipInstalmentRequest(BaseModel):
    scheduled_date: str
    debit_date: str
    allotment_date: str
    nav: Decimal
    amount: Optional[Decimal] = None


class CreateAlertRuleRequest(BaseModel):
    instrument_id: str
    rule_type: AlertRuleType
    threshold: Optional[float] = None
    threshold_percent: Optional[float] = None
    frequency: AlertFrequency = AlertFrequency.DAILY_CLOSE
    repeat_mode: AlertRepeatMode = AlertRepeatMode.COOLDOWN
    cooldown_hours: int = 24
    chat_id: Optional[int] = None


@router.get("/health")
async def health_check() -> Dict[str, Any]:
    settings = get_settings()
    mongo_ok = await db_manager.ping()
    return {
        "status": "ok",
        "mongodb_connected": mongo_ok,
        "mongodb_error": db_manager.last_error,
        "memory_fallback": db_manager.is_memory_fallback,
        "telegram_configured": bool(settings.resolved_telegram_token),
        "stock_provider": "fyers" if (settings.is_fyers_configured and settings.use_fyers) else "yahoo",
        "fyers_configured": settings.is_fyers_configured,
        "vercel": settings.is_vercel,
        "timezone": settings.timezone,
    }


@router.get("/api/v1/portfolio", dependencies=[Depends(verify_api_key)])
async def get_portfolio() -> Dict[str, Any]:
    svc = PortfolioService(get_database())
    return await svc.get_portfolio_summary()


@router.get("/api/v1/instruments", dependencies=[Depends(verify_api_key)])
async def list_instruments(q: Optional[str] = None) -> List[Instrument]:
    repo = InstrumentRepository(get_database())
    if q:
        return await repo.find_by_symbol_or_code(q)
    return await repo.list_all()


@router.post("/api/v1/instruments/stock", dependencies=[Depends(verify_api_key)])
async def register_stock(req: RegisterStockRequest) -> Instrument:
    repo = InstrumentRepository(get_database())
    inst_id = f"stock_{req.exchange.lower()}_{req.symbol.lower()}"
    existing = await repo.get_by_id(inst_id)
    if existing:
        return existing
    fyers_sym = req.fyers_symbol or f"{req.exchange.upper()}:{req.symbol.upper()}-EQ"
    from backend.app.data_sources.yahoo_provider import to_yahoo_symbol
    inst = Instrument(
        _id=inst_id,
        type=InstrumentType.STOCK,
        symbol=req.symbol.upper(),
        exchange=req.exchange.upper(),
        company_name=req.company_name,
        provider_symbols={"fyers": fyers_sym, "yahoo": to_yahoo_symbol(req.symbol, req.exchange)},
    )
    return await repo.upsert(inst)


@router.post("/api/v1/instruments/fund", dependencies=[Depends(verify_api_key)])
async def register_fund(req: RegisterFundRequest) -> Instrument:
    repo = InstrumentRepository(get_database())
    inst_id = f"mf_{req.scheme_code.strip()}"
    existing = await repo.get_by_id(inst_id)
    if existing:
        return existing
    inst = Instrument(
        _id=inst_id,
        type=InstrumentType.MUTUAL_FUND,
        symbol=req.scheme_code.strip(),
        scheme_code=req.scheme_code.strip(),
        company_name=req.scheme_name,
        amc=req.amc,
        category=req.category,
        plan=req.plan,
        option=req.option,
        provider_symbols={"mfapi": req.scheme_code.strip()},
    )
    return await repo.upsert(inst)


@router.get("/api/v1/instruments/{instrument_id}/history", dependencies=[Depends(verify_api_key)])
async def get_history(
    instrument_id: str,
    start_date: str = "2024-01-01",
    end_date: Optional[str] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    db = get_database()
    inst = await InstrumentRepository(db).get_by_id(instrument_id)
    if not inst:
        raise HTTPException(status_code=404, detail="Instrument not found")
    end_d = end_date or today_ist().isoformat()
    svc = MarketDataService(db)
    if inst.type == InstrumentType.STOCK:
        records, freshness, warnings = await svc.get_historical_prices(inst, start_date, end_d, force_refresh)
    else:
        records, freshness, warnings = await svc.get_historical_navs(inst, start_date, end_d, force_refresh)
    return {
        "instrument_id": instrument_id,
        "freshness": freshness.value,
        "warnings": warnings,
        "count": len(records),
        "records": [r.model_dump() for r in records],
    }


@router.get("/api/v1/instruments/{instrument_id}/indicators", dependencies=[Depends(verify_api_key)])
async def get_indicators(instrument_id: str) -> Dict[str, Any]:
    db = get_database()
    inst = await InstrumentRepository(db).get_by_id(instrument_id)
    if not inst:
        raise HTTPException(status_code=404, detail="Instrument not found")
    svc = MarketDataService(db)
    end_d = today_ist().isoformat()
    start_d = "2023-01-01"
    if inst.type == InstrumentType.STOCK:
        records, freshness, _ = await svc.get_historical_prices(inst, start_d, end_d)
        dates = [r.date for r in records]
        closes = [r.close for r in records]
    else:
        records, freshness, _ = await svc.get_historical_navs(inst, start_d, end_d)
        dates = [r.date for r in records]
        closes = [r.nav for r in records]
    snap = compute_indicator_snapshot(instrument_id, dates, closes)
    return {
        "instrument_id": instrument_id,
        "freshness": freshness.value,
        "indicators": snap.model_dump() if snap else None,
    }


@router.get("/api/v1/transactions", dependencies=[Depends(verify_api_key)])
async def list_transactions(instrument_id: Optional[str] = None) -> List[Any]:
    repo = TransactionRepository(get_database())
    if instrument_id:
        return await repo.list_by_instrument(instrument_id)
    return await repo.list_all()


@router.post("/api/v1/transactions", dependencies=[Depends(verify_api_key)])
async def create_transaction(req: CreateTransactionRequest) -> Dict[str, Any]:
    svc = PortfolioService(get_database())
    try:
        tx, holding = await svc.record_transaction(
            instrument_id=req.instrument_id,
            tx_type=req.transaction_type,
            tx_date=req.date,
            units=req.units,
            price_or_nav=req.price_or_nav,
            charges=req.charges,
            taxes=req.taxes,
            notes=req.notes,
        )
        return {"transaction": tx.model_dump(), "holding": holding.model_dump()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/v1/transactions/{tx_id}/reverse", dependencies=[Depends(verify_api_key)])
async def reverse_transaction(tx_id: str, notes: Optional[str] = None) -> Dict[str, Any]:
    svc = PortfolioService(get_database())
    try:
        rev, holding = await svc.reverse_transaction(tx_id, notes)
        return {"reversal": rev.model_dump(), "holding": holding.model_dump()}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/v1/sips", dependencies=[Depends(verify_api_key)])
async def list_sips() -> List[Dict[str, Any]]:
    svc = PortfolioService(get_database())
    sips = await svc.sips.list_all()
    return [await svc.get_sip_summary(s) for s in sips]


@router.post("/api/v1/sips", dependencies=[Depends(verify_api_key)])
async def create_sip(req: CreateSipRequest) -> Any:
    svc = PortfolioService(get_database())
    try:
        return await svc.create_sip(
            instrument_id=req.instrument_id,
            amount=req.amount,
            frequency=req.frequency,
            day_of_month=req.day_of_month,
            start_date=req.start_date,
            end_date=req.end_date,
            step_up_percent=req.step_up_percent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/v1/sips/{sip_id}/instalment", dependencies=[Depends(verify_api_key)])
async def record_sip_instalment(sip_id: str, req: RecordSipInstalmentRequest) -> Any:
    svc = PortfolioService(get_database())
    try:
        return await svc.record_sip_instalment(
            sip_id=sip_id,
            scheduled_date=req.scheduled_date,
            debit_date=req.debit_date,
            allotment_date=req.allotment_date,
            nav=req.nav,
            amount=req.amount,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/v1/watchlist", dependencies=[Depends(verify_api_key)])
async def list_watchlist() -> List[WatchlistItem]:
    return await WatchlistRepository(get_database()).list_all()


@router.post("/api/v1/watchlist/{instrument_id}", dependencies=[Depends(verify_api_key)])
async def add_watchlist(instrument_id: str, notes: Optional[str] = None) -> WatchlistItem:
    return await WatchlistRepository(get_database()).add(
        WatchlistItem(instrument_id=instrument_id, notes=notes)
    )


@router.delete("/api/v1/watchlist/{instrument_id}", dependencies=[Depends(verify_api_key)])
async def remove_watchlist(instrument_id: str) -> Dict[str, bool]:
    removed = await WatchlistRepository(get_database()).remove(instrument_id)
    return {"removed": removed}


@router.get("/api/v1/alerts/rules", dependencies=[Depends(verify_api_key)])
async def list_alert_rules() -> List[AlertRule]:
    return await AlertRepository(get_database()).list_rules()


@router.post("/api/v1/alerts/rules", dependencies=[Depends(verify_api_key)])
async def create_alert_rule(req: CreateAlertRuleRequest) -> AlertRule:
    rule = AlertRule(
        rule_id=f"rule_{uuid.uuid4().hex[:10]}",
        instrument_id=req.instrument_id,
        rule_type=req.rule_type,
        threshold=req.threshold,
        threshold_percent=req.threshold_percent,
        frequency=req.frequency,
        repeat_mode=req.repeat_mode,
        cooldown_hours=req.cooldown_hours,
        chat_id=req.chat_id,
    )
    return await AlertRepository(get_database()).upsert_rule(rule)


@router.get("/api/v1/alerts/events", dependencies=[Depends(verify_api_key)])
async def list_alert_events(limit: int = 50) -> List[Any]:
    return await AlertRepository(get_database()).list_events(limit=limit)


@router.post("/api/v1/alerts/evaluate", dependencies=[Depends(verify_api_key)])
async def evaluate_alerts_now() -> Dict[str, Any]:
    engine = AlertEngine(get_database())
    events = await engine.evaluate_all_active()
    return {"triggered_count": len(events), "events": [e.model_dump() for e in events]}


@router.get("/api/v1/sync/metadata", dependencies=[Depends(verify_api_key)])
async def list_sync_metadata() -> List[Any]:
    return await SyncMetadataRepository(get_database()).list_all()


async def verify_cron_secret(
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
) -> None:
    settings = get_settings()
    secret = settings.cron_secret.strip() or settings.backend_api_key.strip()
    if not secret:
        return
    bearer_ok = authorization == f"Bearer {secret}"
    key_ok = x_api_key == secret
    if not (bearer_ok or key_ok):
        raise HTTPException(status_code=401, detail="Unauthorized cron invocation")


@router.post("/api/v1/telegram/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    settings = get_settings()
    expected_secret = settings.telegram_webhook_secret.strip()
    if expected_secret and x_telegram_bot_api_secret_token != expected_secret:
        raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret")

    token = settings.resolved_telegram_token
    if not token:
        raise HTTPException(status_code=503, detail="Telegram bot token is not configured")

    from telegram_bot.bot import build_telegram_application

    body = await request.json()
    ptb_app = build_telegram_application(token, webhook_mode=True)
    async with ptb_app:
        update = Update.de_json(body, ptb_app.bot)
        try:
            # Vercel kills the function at 60s, and Telegram re-sends any update that isn't answered with a 200:
            # a slow command would then run again and again. Give up cleanly before that and tell the user.
            await asyncio.wait_for(ptb_app.process_update(update), timeout=WEBHOOK_LIMIT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("Telegram update %s took over %ss; answered 200 so Telegram does not resend it",
                           body.get("update_id"), WEBHOOK_LIMIT_SECONDS)
            try:
                target = update.effective_message or (update.callback_query.message if update.callback_query else None)
                if target:
                    await target.reply_text("⏱ That took too long and was stopped. Tap it once more; steps already finished are kept, so it goes faster.")
            except Exception:
                pass
    return {"ok": True}


@router.get("/api/v1/cron/daily-sync", dependencies=[Depends(verify_cron_secret)])
async def cron_daily_sync() -> Dict[str, Any]:
    from backend.app.scheduler.jobs import SchedulerManager

    mgr = SchedulerManager(get_database())
    await mgr.sync_stocks_job()
    await mgr.sync_funds_job()
    await mgr.update_indicators_job()
    await mgr.portfolio_snapshot_job()
    return {"status": "ok", "job": "daily_sync"}


@router.get("/api/v1/cron/evaluate-alerts", dependencies=[Depends(verify_cron_secret)])
async def cron_evaluate_alerts() -> Dict[str, Any]:
    settings = get_settings()
    db = get_database()
    events = await AlertEngine(db).evaluate_all_active()
    delivered = 0
    if events and settings.resolved_telegram_token:
        from telegram import Bot
        from telegram_bot.notifications.dispatcher import deliver_pending_alerts

        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            delivered = await deliver_pending_alerts(bot, db)
    return {"status": "ok", "triggered": len(events), "delivered": delivered}


# ---------------------------------------------------------------------------
# Cron endpoints.  Response codes tell a monitor (cron-job.org, Vercel) what really happened:
#   200  the job ran and did its work
#   204  healthy, but nothing to do right now (market closed / not a trading day); reason in `X-Skip-Reason`
#   401  wrong or missing secret
#   502  the job ran but a required step failed (the body says which)
#   503  the job can't run because of missing configuration (e.g. no Telegram token)
# ---------------------------------------------------------------------------

WEBHOOK_LIMIT_SECONDS = 50  # answer Telegram before Vercel's 60s kill
NIGHTLY_LIMIT_SECONDS = 52  # Vercel stops a function at 60s (vercel.json maxDuration): finish and answer before that
CRON_RUN_KEEP_DAYS = 30


def cron_skipped(reason: str) -> Response:
    return Response(status_code=204, headers={"X-Cron-Result": "skipped", "X-Skip-Reason": reason})


def cron_json(payload: Dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status_code)


async def record_cron_run(job: str, status_code: int, payload: Dict[str, Any], started: float, request: Optional[Request] = None) -> None:
    """Keep a short history of cron runs in MongoDB (see /api/v1/cron/status). Never lets bookkeeping fail a job."""
    try:
        db = get_database()
        await db["cron_runs"].insert_one({
            "job": job, "at": datetime.utcnow(), "http_status": status_code, "seconds": round(time.monotonic() - started, 1),
            "triggered_by": (request.headers.get("user-agent", "")[:40] if request else ""), "result": payload,
        })
        await db["cron_runs"].delete_many({"at": {"$lt": datetime.utcnow() - timedelta(days=CRON_RUN_KEEP_DAYS)}})
    except Exception as exc:
        logger.info("Could not record cron run for %s: %s", job, exc)


@router.get("/api/v1/cron/market-check", dependencies=[Depends(verify_cron_secret)])
async def cron_market_check(request: Request, force: bool = False) -> Response:
    """Call every 10-15 minutes from an external scheduler (e.g. cron-job.org).

    200 = market open and the check ran; 204 = market closed (nothing to do, so safe to schedule around the clock);
    502 = market open but the check failed. `?force=true` runs the check regardless of market hours (for testing).
    """
    from backend.app.alerts.market_monitor import MarketMonitor
    from backend.app.utils.market_calendar import is_market_open

    if not force and not is_market_open():
        return cron_skipped("market closed")
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return cron_json({"status": "error", "reason": "Telegram token not configured"}, 503)
    from telegram import Bot

    started = time.monotonic()
    try:
        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            result = await MarketMonitor(get_database()).run(bot, force=force)
    except Exception as exc:
        logger.exception("market-check failed")
        payload = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
        await record_cron_run("market-check", 502, payload, started, request)
        return cron_json(payload, 502)
    await record_cron_run("market-check", 200, result, started, request)
    return cron_json(result)


@router.get("/api/v1/cron/nightly", dependencies=[Depends(verify_cron_secret)])
async def cron_nightly(request: Request) -> Response:
    """After-close job. Order matters, because Vercel stops the function at 60 seconds:
    1. the data the summary depends on (prices, NAVs, indicators, snapshot)   -> required
    2. the daily summary, then SIP check-ins and alerts                       -> required
    3. optional upkeep (valuation, fund ratings, stock ideas, debt shortlist)  -> only while time remains
    """
    from backend.app.scheduler.jobs import SchedulerManager
    from backend.app.utils.market_calendar import is_trading_day

    if not is_trading_day(today_ist()):
        return cron_skipped("not a trading day")
    started = time.monotonic()

    def left() -> float:
        return NIGHTLY_LIMIT_SECONDS - (time.monotonic() - started)

    db = get_database()
    mgr = SchedulerManager(db)
    steps: Dict[str, str] = {}
    failed: List[str] = []

    # 1. data the summary depends on
    for name, fn in (
        ("stocks", mgr.sync_stocks_job),
        ("funds", mgr.sync_funds_job),
        ("indicators", mgr.update_indicators_job),
        ("snapshot", mgr.portfolio_snapshot_job),
    ):
        try:
            await asyncio.wait_for(fn(), timeout=max(5.0, left() - 20))
            steps[name] = "ok"
        except Exception as exc:  # one failing step must not stop the summary
            steps[name] = f"error: {type(exc).__name__}: {exc}"
            failed.append(name)

    # 2. messages: the summary first
    settings = get_settings()
    if not settings.resolved_telegram_token:
        steps["telegram"] = "error: token not configured"
        failed.append("telegram")
    else:
        from telegram import Bot
        from telegram_bot.notifications.dispatcher import deliver_pending_alerts, send_daily_summary

        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            try:
                steps["summary_sent"] = str(await asyncio.wait_for(send_daily_summary(bot, db), timeout=max(5.0, left())))
            except Exception as exc:
                steps["summary_sent"] = f"error: {type(exc).__name__}: {exc}"
                failed.append("summary_sent")
            try:
                from telegram_bot.handlers.advisor import send_sip_review

                steps["sip_review_sent"] = str(await asyncio.wait_for(send_sip_review(bot, db), timeout=max(5.0, left() - 10)))
            except Exception as exc:
                steps["sip_review_sent"] = f"error: {type(exc).__name__}: {exc}"
            try:
                await asyncio.wait_for(AlertEngine(db).evaluate_all_active(), timeout=max(5.0, left() - 10))
                await asyncio.wait_for(deliver_pending_alerts(bot, db), timeout=max(5.0, left() - 5))
                steps["alerts"] = "ok"
            except Exception as exc:
                steps["alerts"] = f"error: {type(exc).__name__}: {exc}"

    # 3. optional upkeep, only while there is time left; a failure here never changes the result
    async def valuation() -> str:
        from backend.app.services.valuation_service import ValuationService

        await ValuationService(db).update_latest()
        return "ok"

    async def scorecards() -> str:
        from backend.app.services.advisor_service import AdvisorService

        return str(await AdvisorService(db).warm_scorecards(max_funds=2))

    async def ideas() -> str:
        from backend.app.services.stock_ideas_service import StockIdeasService

        return str(await StockIdeasService(db).refresh_chunk(max_stocks=15, budget_seconds=min(20.0, max(1.0, left() - 8))))

    async def debt() -> str:
        from backend.app.services.debt_screener_service import DebtPending, DebtScreenerService

        try:
            res = await DebtScreenerService(db).screen(budget_seconds=max(5.0, left() - 8))
        except DebtPending as pending:
            return f"gathering ({pending.done}/{pending.total}), will continue tomorrow"
        return str(sum(len(k["picks"]) for k in res["kinds"]))

    for name, fn, needs in (("valuation", valuation, 5), ("scorecards_warmed", scorecards, 15),
                            ("stock_ideas", ideas, 15), ("debt_funds", debt, 15)):
        if left() < needs:
            steps[name] = "skipped: out of time"
            continue
        try:
            steps[name] = await asyncio.wait_for(fn(), timeout=max(3.0, left() - 3))
        except Exception as exc:
            steps[name] = f"error: {type(exc).__name__}: {exc}"

    if failed:
        payload = {"status": "error", "job": "nightly", "failed": failed, "steps": steps}
        await record_cron_run("nightly", 502, payload, started, request)
        return cron_json(payload, 502)
    payload = {"status": "ok", "job": "nightly", "steps": steps}
    await record_cron_run("nightly", 200, payload, started, request)
    return cron_json(payload)


@router.get("/api/v1/cron/weekly-digest", dependencies=[Depends(verify_cron_secret)])
async def cron_weekly_digest(request: Request) -> Response:
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return cron_json({"status": "error", "reason": "Telegram token not configured"}, 503)
    from telegram import Bot
    from telegram_bot.notifications.dispatcher import send_weekly_digest

    started = time.monotonic()
    try:
        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            sent = await send_weekly_digest(bot, get_database())
    except Exception as exc:
        logger.exception("weekly-digest failed")
        payload = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
        await record_cron_run("weekly-digest", 502, payload, started, request)
        return cron_json(payload, 502)
    payload = {"status": "ok", "sent": sent}
    await record_cron_run("weekly-digest", 200, payload, started, request)
    return cron_json(payload)


@router.get("/api/v1/cron/daily-summary", dependencies=[Depends(verify_cron_secret)])
async def cron_daily_summary(request: Request) -> Response:
    """Send the daily summary on its own (the nightly job already does this; use this to re-send by hand)."""
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return cron_json({"status": "error", "reason": "Telegram token not configured"}, 503)
    from telegram import Bot
    from telegram_bot.notifications.dispatcher import send_daily_summary

    started = time.monotonic()
    try:
        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            sent = await send_daily_summary(bot, get_database())
    except Exception as exc:
        logger.exception("daily-summary failed")
        payload = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
        await record_cron_run("daily-summary", 502, payload, started, request)
        return cron_json(payload, 502)
    payload = {"status": "ok", "sent": sent}
    await record_cron_run("daily-summary", 200, payload, started, request)
    return cron_json(payload)


@router.get("/api/v1/cron/status", dependencies=[Depends(verify_cron_secret)])
async def cron_status(limit: int = 20) -> Dict[str, Any]:
    """The most recent cron runs (newest first): did the Vercel cron fire, how long it took, which step failed."""
    docs = await get_database()["cron_runs"].find({}).sort("at", -1).to_list(max(1, min(limit, 100)))
    runs = [{"job": d["job"], "at": d["at"].isoformat() + "Z", "http_status": d["http_status"], "seconds": d["seconds"],
             "triggered_by": d.get("triggered_by", ""), "failed": (d.get("result") or {}).get("failed"),
             "steps": (d.get("result") or {}).get("steps")} for d in docs]
    return {"count": len(runs), "runs": runs}


# ---------------------------------------------------------------------------
# Webhook setup helpers (call once after each deployment)
# ---------------------------------------------------------------------------


@router.post("/api/v1/setup/register-webhook")
async def register_webhook(x_api_key: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Register this deployment's URL as the Telegram webhook.

    Call once after every deploy:
      POST https://financetar.vercel.app/api/v1/setup/register-webhook
      X-API-Key: <BACKEND_API_KEY>   (omit header if BACKEND_API_KEY is blank)
    """
    import httpx

    settings = get_settings()
    expected = settings.backend_api_key.strip()
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid X-API-Key")

    token = settings.resolved_telegram_token
    if not token:
        raise HTTPException(status_code=503, detail="Telegram token not configured")

    base = settings.backend_base_url.rstrip("/")
    webhook_url = f"{base}/api/v1/telegram/webhook"

    payload: Dict[str, Any] = {"url": webhook_url}
    secret = settings.telegram_webhook_secret.strip()
    if secret:
        payload["secret_token"] = secret

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"https://api.telegram.org/bot{token}/setWebhook",
            json=payload,
        )
        result = resp.json()

    return {
        "webhook_url": webhook_url,
        "secret_sent": bool(secret),
        "telegram_response": result,
    }


@router.get("/api/v1/setup/webhook-info")
async def get_webhook_info() -> Dict[str, Any]:
    """Check the currently registered Telegram webhook (no auth required)."""
    import httpx

    settings = get_settings()
    token = settings.resolved_telegram_token
    if not token:
        raise HTTPException(status_code=503, detail="Telegram token not configured")

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"https://api.telegram.org/bot{token}/getWebhookInfo")
    return resp.json()


@router.delete("/api/v1/setup/delete-webhook")
async def delete_webhook(x_api_key: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Remove the Telegram webhook (useful when switching to long-polling locally)."""
    import httpx

    settings = get_settings()
    expected = settings.backend_api_key.strip()
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid X-API-Key")

    token = settings.resolved_telegram_token
    if not token:
        raise HTTPException(status_code=503, detail="Telegram token not configured")

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"https://api.telegram.org/bot{token}/deleteWebhook",
            json={"drop_pending_updates": False},
        )
    return resp.json()


# ---------------------------------------------------------------------------
# Zerodha Kite Connect login redirect target
# ---------------------------------------------------------------------------

def _zerodha_page(title: str, body: str, ok: bool) -> HTMLResponse:
    color = "#16a34a" if ok else "#dc2626"
    return HTMLResponse(
        f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<body style='font-family:system-ui;max-width:28rem;margin:4rem auto;padding:0 1rem'>"
        f"<h2 style='color:{color}'>{title}</h2><p>{body}</p>",
        status_code=200 if ok else 400,
    )


@router.get("/api/v1/zerodha/callback")
async def zerodha_callback(request_token: Optional[str] = None, status: Optional[str] = None) -> HTMLResponse:
    """Set this URL as the Redirect URL of your Kite Connect app; completes the login automatically."""
    from backend.app.data_sources.zerodha_client import ZerodhaClient, ZerodhaError
    from backend.app.database.repositories import BotStateRepository
    from backend.app.services.zerodha_sync import ZerodhaSessionRepository

    if status != "success" or not request_token:
        return _zerodha_page("Zerodha login failed", "Kite did not return a request token. Try /zerodha again.", False)
    try:
        client = ZerodhaClient()
        data = await client.exchange_request_token(request_token)
    except ZerodhaError as exc:
        return _zerodha_page("Zerodha login failed", f"{exc}. Tokens are single-use; start again with /zerodha.", False)

    db = get_database()
    await ZerodhaSessionRepository(db).save(data["access_token"], data.get("user_name", ""))
    token = get_settings().resolved_telegram_token
    if token:
        from telegram import Bot

        try:
            async with Bot(token=token) as bot:
                for chat in await BotStateRepository(db).list_all():
                    await bot.send_message(chat.chat_id, "✅ Zerodha login successful. Send /zsync to import your holdings.")
        except Exception:  # the page below still tells the user
            pass
    return _zerodha_page("Zerodha connected", "You can close this tab and return to Telegram. Send /zsync there.", True)
