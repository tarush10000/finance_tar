"""APScheduler job orchestration with per-job locks and execution tracking."""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Coroutine, Dict

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.app.alerts.engine import AlertEngine
from backend.app.calculations.indicators import compute_indicator_snapshot
from backend.app.database.repositories import IndicatorRepository, InstrumentRepository, NavRepository, PriceRepository
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import InstrumentType
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import IST, is_market_open, is_trading_day, today_ist

logger = logging.getLogger(__name__)


class SchedulerManager:
    """Manages periodic background jobs in IST with execution metadata and locks."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.scheduler = AsyncIOScheduler(timezone=IST)
        self._locks: Dict[str, asyncio.Lock] = {}
        self.job_status: Dict[str, Dict[str, Any]] = {}

    def _get_lock(self, job_id: str) -> asyncio.Lock:
        if job_id not in self._locks:
            self._locks[job_id] = asyncio.Lock()
        return self._locks[job_id]

    async def _run_guarded(self, job_id: str, coro_fn: Callable[[], Coroutine[Any, Any, None]]) -> None:
        lock = self._get_lock(job_id)
        if lock.locked():
            logger.info("Skipping %s: previous execution still running", job_id)
            return

        async with lock:
            start = time.monotonic()
            started_at = datetime.now(IST).isoformat()
            try:
                await coro_fn()
                self.job_status[job_id] = {
                    "job_id": job_id,
                    "last_run": started_at,
                    "status": "OK",
                    "duration_sec": round(time.monotonic() - start, 3),
                    "error": None,
                }
            except Exception as exc:
                logger.exception("Scheduled job %s failed", job_id)
                self.job_status[job_id] = {
                    "job_id": job_id,
                    "last_run": started_at,
                    "status": "ERROR",
                    "duration_sec": round(time.monotonic() - start, 3),
                    "error": str(exc),
                }

    async def sync_stocks_job(self) -> None:
        if not is_trading_day(today_ist()):
            return
        data_svc = MarketDataService(self.db)
        inst_repo = InstrumentRepository(self.db)
        stocks = await inst_repo.list_all(InstrumentType.STOCK)
        end_d = today_ist().isoformat()
        start_d = (today_ist() - timedelta(days=7)).isoformat()
        for stock in stocks:
            await data_svc.get_historical_prices(stock, start_d, end_d)

    async def sync_funds_job(self) -> None:
        data_svc = MarketDataService(self.db)
        inst_repo = InstrumentRepository(self.db)
        funds = await inst_repo.list_all(InstrumentType.MUTUAL_FUND)
        end_d = today_ist().isoformat()
        start_d = (today_ist() - timedelta(days=10)).isoformat()
        for fund in funds:
            await data_svc.get_historical_navs(fund, start_d, end_d)

    async def update_indicators_job(self) -> None:
        inst_repo = InstrumentRepository(self.db)
        price_repo = PriceRepository(self.db)
        nav_repo = NavRepository(self.db)
        ind_repo = IndicatorRepository(self.db)

        for inst in await inst_repo.list_all():
            if inst.type == InstrumentType.STOCK:
                series = await price_repo.get_series(inst.id)
                dates = [p.date for p in series]
                closes = [p.close for p in series]
            else:
                series = await nav_repo.get_series(inst.id)
                dates = [n.date for n in series]
                closes = [n.nav for n in series]
            snap = compute_indicator_snapshot(inst.id, dates, closes)
            if snap:
                await ind_repo.upsert(snap)

    async def evaluate_alerts_job(self) -> None:
        engine = AlertEngine(self.db)
        await engine.evaluate_all_active()

    async def market_hours_alerts_job(self) -> None:
        if not is_market_open():
            return
        await self.evaluate_alerts_job()

    async def portfolio_snapshot_job(self) -> None:
        svc = PortfolioService(self.db)
        await svc.save_daily_snapshot()

    def start(self) -> None:
        self.scheduler.add_job(
            lambda: self._run_guarded("daily_ohlc_sync", self.sync_stocks_job),
            CronTrigger(hour=16, minute=0, timezone=IST),
            id="daily_ohlc_sync",
            replace_existing=True,
        )
        self.scheduler.add_job(
            lambda: self._run_guarded("daily_nav_sync", self.sync_funds_job),
            CronTrigger(hour=23, minute=0, timezone=IST),  # AMFI NAVs land ~9-11pm
            id="daily_nav_sync",
            replace_existing=True,
        )
        self.scheduler.add_job(
            lambda: self._run_guarded("indicator_update", self.update_indicators_job),
            CronTrigger(hour=16, minute=30, timezone=IST),
            id="indicator_update",
            replace_existing=True,
        )
        self.scheduler.add_job(
            lambda: self._run_guarded("market_alert_eval", self.market_hours_alerts_job),
            IntervalTrigger(minutes=15),
            id="market_alert_eval",
            replace_existing=True,
        )
        self.scheduler.add_job(
            lambda: self._run_guarded("portfolio_snapshot", self.portfolio_snapshot_job),
            CronTrigger(hour=23, minute=30, timezone=IST),
            id="portfolio_snapshot",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info("APScheduler started with IST jobs.")

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("APScheduler stopped.")
