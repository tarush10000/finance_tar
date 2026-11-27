"""MongoDB index definitions for all collections.

Note: Historical prices, fund NAVs, and transactions intentionally have NO TTL expiry.
"""

from typing import Any

from pymongo import ASCENDING, DESCENDING


async def ensure_indexes(db: Any) -> None:
    """Create all required indexes idempotently."""
    # instruments
    await db["instruments"].create_index([("symbol", ASCENDING)])
    await db["instruments"].create_index([("scheme_code", ASCENDING)])
    await db["instruments"].create_index([("type", ASCENDING), ("active", ASCENDING)])

    # daily_prices: unique (instrument_id, date)
    await db["daily_prices"].create_index(
        [("instrument_id", ASCENDING), ("date", ASCENDING)], unique=True
    )
    await db["daily_prices"].create_index([("date", DESCENDING)])

    # fund_nav: unique (instrument_id, date)
    await db["fund_nav"].create_index(
        [("instrument_id", ASCENDING), ("date", ASCENDING)], unique=True
    )
    await db["fund_nav"].create_index([("date", DESCENDING)])

    # fundamentals
    await db["fundamentals"].create_index(
        [("instrument_id", ASCENDING), ("period_end", ASCENDING)], unique=True
    )

    # transactions
    await db["transactions"].create_index([("tx_id", ASCENDING)], unique=True)
    await db["transactions"].create_index(
        [("instrument_id", ASCENDING), ("date", ASCENDING)]
    )

    # holdings
    await db["holdings"].create_index([("instrument_id", ASCENDING)], unique=True)

    # sip_schedules
    await db["sip_schedules"].create_index([("sip_id", ASCENDING)], unique=True)
    await db["sip_schedules"].create_index([("instrument_id", ASCENDING), ("status", ASCENDING)])

    # watchlists
    await db["watchlists"].create_index([("instrument_id", ASCENDING)], unique=True)

    # indicators
    await db["indicators"].create_index(
        [("instrument_id", ASCENDING), ("date", ASCENDING)], unique=True
    )

    # portfolio_snapshots
    await db["portfolio_snapshots"].create_index([("date", ASCENDING)], unique=True)

    # alert_rules & alert_events
    await db["alert_rules"].create_index([("rule_id", ASCENDING)], unique=True)
    await db["alert_rules"].create_index([("active", ASCENDING), ("instrument_id", ASCENDING)])
    await db["alert_events"].create_index([("event_id", ASCENDING)], unique=True)
    await db["alert_events"].create_index([("delivery_status", ASCENDING), ("triggered_at", DESCENDING)])

    # sync_metadata
    await db["sync_metadata"].create_index([("sync_key", ASCENDING)], unique=True)

    # calculation_metadata
    await db["calculation_metadata"].create_index([("metric_name", ASCENDING)], unique=True)

    # bot_state
    await db["bot_state"].create_index([("chat_id", ASCENDING)], unique=True)
