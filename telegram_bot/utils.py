"""Small helpers shared by Telegram handlers."""

import re
from typing import Any

_MD_SPECIAL = re.compile(r"([_*`\[])")


def esc(value: Any) -> str:
    """Escape text for Telegram legacy Markdown so fund/company names can't break parsing."""
    return _MD_SPECIAL.sub(r"\\\1", str(value))


async def backfill_history(db: Any, instrument: Any, days: int = 400) -> None:
    """Best-effort history sync after registering an instrument (needed for indicators/alerts)."""
    from datetime import timedelta

    from backend.app.ingestion.data_service import MarketDataService
    from backend.app.models.schemas import InstrumentType
    from backend.app.utils.market_calendar import today_ist

    svc = MarketDataService(db)
    end_d = today_ist()
    start_d = (end_d - timedelta(days=days)).isoformat()
    try:
        if instrument.type == InstrumentType.STOCK:
            await svc.get_historical_prices(instrument, start_d, end_d.isoformat())
        else:
            await svc.get_historical_navs(instrument, start_d, end_d.isoformat())
    except Exception:  # never block a wizard on data sync
        pass
