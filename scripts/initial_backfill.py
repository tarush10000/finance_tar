"""Initial historical backfill script for registered instruments."""

import asyncio
import sys
from datetime import timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.database.connection import db_manager
from backend.app.database.indexes import ensure_indexes
from backend.app.database.repositories import InstrumentRepository
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import InstrumentType
from backend.app.utils.market_calendar import today_ist


async def run_backfill(days: int = 365) -> None:
    db = await db_manager.connect()
    await ensure_indexes(db)
    svc = MarketDataService(db)
    instruments = await InstrumentRepository(db).list_all()
    end_d = today_ist().isoformat()
    start_d = (today_ist() - timedelta(days=days)).isoformat()

    for inst in instruments:
        if inst.type == InstrumentType.STOCK:
            recs, freshness, warnings = await svc.get_historical_prices(inst, start_d, end_d)
        else:
            recs, freshness, warnings = await svc.get_historical_navs(inst, start_d, end_d)
        print(f"{inst.id}: {len(recs)} records ({freshness.value}) warnings={len(warnings)}")

    await db_manager.close()


if __name__ == "__main__":
    asyncio.run(run_backfill())
