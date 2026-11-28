"""Wipe stored data so you can start fresh."""

from typing import Any, Dict

# Everything you entered or that was imported/cached from your activity
USER_DATA = [
    "transactions", "holdings", "sip_schedules", "watchlists", "alert_rules", "alert_events",
    "portfolio_snapshots", "instruments", "daily_prices", "fund_nav", "indicators",
    "sync_metadata", "calculation_metadata", "fundamentals",
]
# Chat preferences, Zerodha login session and in-progress wizard state
SETTINGS = ["bot_state", "broker_sessions", "ptb_state"]


async def reset_data(db: Any, include_settings: bool = False) -> Dict[str, int]:
    """Delete all documents from the app's collections. Returns {collection: deleted_count}."""
    deleted: Dict[str, int] = {}
    for name in USER_DATA + (SETTINGS if include_settings else []):
        res = await db[name].delete_many({})
        deleted[name] = int(getattr(res, "deleted_count", 0))
    return deleted
