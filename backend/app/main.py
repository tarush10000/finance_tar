"""FastAPI application entrypoint."""

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from backend.app.api.routes import router
from backend.app.config import get_settings
from backend.app.database.connection import db_manager
from backend.app.database.indexes import ensure_indexes

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# httpx logs every request URL at INFO, and Telegram's URLs contain the bot token: keep that out of the logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    db = await db_manager.connect()
    try:
        await ensure_indexes(db)
    except Exception as exc:
        logger.warning("Index creation skipped or failed: %s", exc)
    scheduler = None
    if not settings.is_vercel:
        from backend.app.scheduler.jobs import SchedulerManager

        scheduler = SchedulerManager(db)
        scheduler.start()
    app.state.scheduler = scheduler
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown()
        await db_manager.close()


app = FastAPI(
    title="Investment Monitor API",
    version="1.0.0",
    description="Personal Indian stocks, mutual funds, and SIP monitoring backend.",
    lifespan=lifespan,
)
app.include_router(router)
