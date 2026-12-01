"""FastAPI REST endpoints for Investment Monitor."""

import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi.responses import HTMLResponse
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
        await ptb_app.process_update(update)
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


@router.get("/api/v1/cron/market-check", dependencies=[Depends(verify_cron_secret)])
async def cron_market_check(force: bool = False) -> Dict[str, Any]:
    """Call every 10-15 minutes from an external scheduler (e.g. cron-job.org).

    Exits immediately outside NSE market hours, so it is safe to schedule around the clock.
    `?force=true` runs the check regardless of market hours (for testing).
    """
    from backend.app.alerts.market_monitor import MarketMonitor
    from backend.app.utils.market_calendar import is_market_open

    if not force and not is_market_open():
        return {"status": "skipped", "reason": "market closed"}
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return {"status": "skipped", "reason": "Telegram token not configured"}
    from telegram import Bot

    bot = Bot(token=settings.resolved_telegram_token)
    async with bot:
        return await MarketMonitor(get_database()).run(bot, force=force)


@router.get("/api/v1/cron/nightly", dependencies=[Depends(verify_cron_secret)])
async def cron_nightly() -> Dict[str, Any]:
    """After-close job: refresh prices and NAVs (published ~9-11pm), indicators, snapshot, alerts, summary."""
    from backend.app.scheduler.jobs import SchedulerManager
    from backend.app.utils.market_calendar import is_trading_day

    if not is_trading_day(today_ist()):
        return {"status": "skipped", "reason": "not a trading day"}
    db = get_database()
    mgr = SchedulerManager(db)
    steps: Dict[str, str] = {}
    for name, fn in (
        ("stocks", mgr.sync_stocks_job),
        ("funds", mgr.sync_funds_job),
        ("indicators", mgr.update_indicators_job),
        ("snapshot", mgr.portfolio_snapshot_job),
    ):
        try:
            await fn()
            steps[name] = "ok"
        except Exception as exc:  # one failing step must not block the summary
            steps[name] = f"error: {exc}"
    # background upkeep for the advisor, screener and stock ideas (each step is optional and time-boxed)
    try:
        from backend.app.services.valuation_service import ValuationService

        val = ValuationService(db)
        await val.update_latest()
        steps["valuation"] = "ok"
    except Exception as exc:
        steps["valuation"] = f"error: {exc}"
    try:
        from backend.app.services.advisor_service import AdvisorService

        steps["scorecards_warmed"] = str(await AdvisorService(db).warm_scorecards(max_funds=2))
    except Exception as exc:
        steps["scorecards_warmed"] = f"error: {exc}"
    try:
        from backend.app.services.stock_ideas_service import StockIdeasService

        steps["stock_ideas"] = str(await StockIdeasService(db).refresh_chunk(max_stocks=15, budget_seconds=20))
    except Exception as exc:
        steps["stock_ideas"] = f"error: {exc}"
    settings = get_settings()
    if settings.resolved_telegram_token:
        from telegram import Bot
        from telegram_bot.notifications.dispatcher import deliver_pending_alerts, send_daily_summary

        bot = Bot(token=settings.resolved_telegram_token)
        async with bot:
            try:
                from telegram_bot.handlers.advisor import send_sip_review

                steps["sip_review_sent"] = str(await send_sip_review(bot, db))
            except Exception as exc:
                steps["sip_review_sent"] = f"error: {exc}"
            try:
                await AlertEngine(db).evaluate_all_active()
                await deliver_pending_alerts(bot, db)
                steps["alerts"] = "ok"
            except Exception as exc:
                steps["alerts"] = f"error: {exc}"
            try:
                steps["summary_sent"] = str(await send_daily_summary(bot, db))
            except Exception as exc:
                steps["summary_sent"] = f"error: {exc}"
    return {"status": "ok", "job": "nightly", "steps": steps}


@router.get("/api/v1/cron/weekly-digest", dependencies=[Depends(verify_cron_secret)])
async def cron_weekly_digest() -> Dict[str, Any]:
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return {"status": "skipped", "reason": "Telegram token not configured"}
    from telegram import Bot
    from telegram_bot.notifications.dispatcher import send_weekly_digest

    bot = Bot(token=settings.resolved_telegram_token)
    async with bot:
        sent = await send_weekly_digest(bot, get_database())
    return {"status": "ok", "sent": sent}


@router.get("/api/v1/cron/daily-summary", dependencies=[Depends(verify_cron_secret)])
async def cron_daily_summary() -> Dict[str, Any]:
    settings = get_settings()
    if not settings.resolved_telegram_token:
        return {"status": "skipped", "reason": "Telegram token not configured"}
    from telegram import Bot
    from telegram_bot.notifications.dispatcher import send_daily_summary

    bot = Bot(token=settings.resolved_telegram_token)
    async with bot:
        sent = await send_daily_summary(bot, get_database())
    return {"status": "ok", "sent": sent}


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
