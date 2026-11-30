"""Repository layer abstracting MongoDB operations."""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from pymongo import ASCENDING, DESCENDING, UpdateOne

from backend.app.models.schemas import (
    AlertEvent,
    AlertRule,
    BotSettings,
    DailyPrice,
    DeliveryStatus,
    FundNav,
    Holding,
    IndicatorSnapshot,
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    SipSchedule,
    SyncMetadata,
    Transaction,
    WatchlistItem,
)


class InstrumentRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["instruments"]

    async def upsert(self, instrument: Instrument) -> Instrument:
        doc = instrument.model_dump(by_alias=True)
        doc["updated_at"] = datetime.utcnow()
        await self.col.update_one({"_id": doc["_id"]}, {"$set": doc}, upsert=True)
        return instrument

    async def get_by_id(self, instrument_id: str) -> Optional[Instrument]:
        doc = await self.col.find_one({"_id": instrument_id})
        return Instrument(**doc) if doc else None

    async def find_by_symbol_or_code(self, query: str) -> List[Instrument]:
        regex = {"$regex": re.escape(query), "$options": "i"}
        docs = await self.col.find(
            {
                "$or": [
                    {"symbol": regex},
                    {"company_name": regex},
                    {"scheme_code": regex},
                    {"_id": regex},
                ]
            }
        ).limit(20).to_list(20)
        return [Instrument(**d) for d in docs]

    async def list_all(self, inst_type: Optional[InstrumentType] = None, active_only: bool = True) -> List[Instrument]:
        filt: Dict[str, Any] = {}
        if inst_type:
            filt["type"] = inst_type.value
        if active_only:
            filt["active"] = True
        docs = await self.col.find(filt).sort("symbol", ASCENDING).to_list(None)
        return [Instrument(**d) for d in docs]


class PriceRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["daily_prices"]

    async def bulk_upsert(self, prices: List[DailyPrice]) -> int:
        if not prices:
            return 0
        ops = [
            UpdateOne(
                {"instrument_id": p.instrument_id, "date": p.date},
                {"$set": p.model_dump()},
                upsert=True,
            )
            for p in prices
        ]
        res = await self.col.bulk_write(ops, ordered=False)
        return int(getattr(res, "upserted_count", 0) + getattr(res, "modified_count", 0))

    async def get_series(
        self, instrument_id: str, start_date: Optional[str] = None, end_date: Optional[str] = None
    ) -> List[DailyPrice]:
        filt: Dict[str, Any] = {"instrument_id": instrument_id}
        if start_date or end_date:
            date_filt: Dict[str, Any] = {}
            if start_date:
                date_filt["$gte"] = start_date
            if end_date:
                date_filt["$lte"] = end_date
            filt["date"] = date_filt
        docs = await self.col.find(filt).sort("date", ASCENDING).to_list(None)
        return [DailyPrice(**d) for d in docs]

    async def get_latest(self, instrument_id: str) -> Optional[DailyPrice]:
        docs = await self.col.find({"instrument_id": instrument_id}).sort("date", DESCENDING).limit(1).to_list(1)
        return DailyPrice(**docs[0]) if docs else None

    async def get_existing_dates(self, instrument_id: str, start_date: str, end_date: str) -> List[str]:
        docs = await self.col.find(
            {"instrument_id": instrument_id, "date": {"$gte": start_date, "$lte": end_date}}
        ).sort("date", ASCENDING).to_list(None)
        return [d["date"] for d in docs]


class NavRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["fund_nav"]

    async def bulk_upsert(self, navs: List[FundNav]) -> int:
        if not navs:
            return 0
        ops = [
            UpdateOne(
                {"instrument_id": n.instrument_id, "date": n.date},
                {"$set": n.model_dump()},
                upsert=True,
            )
            for n in navs
        ]
        res = await self.col.bulk_write(ops, ordered=False)
        return int(getattr(res, "upserted_count", 0) + getattr(res, "modified_count", 0))

    async def get_series(
        self, instrument_id: str, start_date: Optional[str] = None, end_date: Optional[str] = None
    ) -> List[FundNav]:
        filt: Dict[str, Any] = {"instrument_id": instrument_id}
        if start_date or end_date:
            date_filt: Dict[str, Any] = {}
            if start_date:
                date_filt["$gte"] = start_date
            if end_date:
                date_filt["$lte"] = end_date
            filt["date"] = date_filt
        docs = await self.col.find(filt).sort("date", ASCENDING).to_list(None)
        return [FundNav(**d) for d in docs]

    async def get_latest(self, instrument_id: str) -> Optional[FundNav]:
        docs = await self.col.find({"instrument_id": instrument_id}).sort("date", DESCENDING).limit(1).to_list(1)
        return FundNav(**docs[0]) if docs else None


class TransactionRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["transactions"]

    async def create(self, tx: Transaction) -> Transaction:
        await self.col.insert_one(tx.model_dump())
        return tx

    async def get_by_id(self, tx_id: str) -> Optional[Transaction]:
        doc = await self.col.find_one({"tx_id": tx_id})
        return Transaction(**doc) if doc else None

    async def list_by_instrument(self, instrument_id: str) -> List[Transaction]:
        docs = await self.col.find({"instrument_id": instrument_id}).sort("date", ASCENDING).to_list(None)
        return [Transaction(**d) for d in docs]

    async def list_all(self) -> List[Transaction]:
        docs = await self.col.find({}).sort("date", ASCENDING).to_list(None)
        return [Transaction(**d) for d in docs]


class HoldingRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["holdings"]

    async def upsert(self, holding: Holding) -> Holding:
        await self.col.update_one(
            {"instrument_id": holding.instrument_id},
            {"$set": holding.model_dump()},
            upsert=True,
        )
        return holding

    async def get_by_instrument(self, instrument_id: str) -> Optional[Holding]:
        doc = await self.col.find_one({"instrument_id": instrument_id})
        return Holding(**doc) if doc else None

    async def list_all(self, inst_type: Optional[InstrumentType] = None) -> List[Holding]:
        filt: Dict[str, Any] = {}
        if inst_type:
            filt["instrument_type"] = inst_type.value
        docs = await self.col.find(filt).to_list(None)
        return [Holding(**d) for d in docs]


class SipRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["sip_schedules"]

    async def upsert(self, sip: SipSchedule) -> SipSchedule:
        sip.updated_at = datetime.utcnow()
        await self.col.update_one({"sip_id": sip.sip_id}, {"$set": sip.model_dump()}, upsert=True)
        return sip

    async def get_by_id(self, sip_id: str) -> Optional[SipSchedule]:
        doc = await self.col.find_one({"sip_id": sip_id})
        return SipSchedule(**doc) if doc else None

    async def list_all(self) -> List[SipSchedule]:
        docs = await self.col.find({}).sort("created_at", DESCENDING).to_list(None)
        return [SipSchedule(**d) for d in docs]


class WatchlistRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["watchlists"]

    async def add(self, item: WatchlistItem) -> WatchlistItem:
        await self.col.update_one(
            {"instrument_id": item.instrument_id},
            {"$set": item.model_dump()},
            upsert=True,
        )
        return item

    async def add_if_missing(self, item: WatchlistItem) -> bool:
        """Add without overwriting an existing entry's notes/target. Returns True if newly added."""
        if await self.col.find_one({"instrument_id": item.instrument_id}):
            return False
        await self.col.update_one(
            {"instrument_id": item.instrument_id}, {"$setOnInsert": item.model_dump()}, upsert=True
        )
        return True

    async def remove(self, instrument_id: str) -> bool:
        res = await self.col.delete_one({"instrument_id": instrument_id})
        return int(getattr(res, "deleted_count", 0)) > 0

    async def list_all(self) -> List[WatchlistItem]:
        docs = await self.col.find({}).sort("added_at", DESCENDING).to_list(None)
        return [WatchlistItem(**d) for d in docs]


class IndicatorRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["indicators"]

    async def upsert(self, snap: IndicatorSnapshot) -> IndicatorSnapshot:
        await self.col.update_one(
            {"instrument_id": snap.instrument_id, "date": snap.date},
            {"$set": snap.model_dump()},
            upsert=True,
        )
        return snap

    async def get_latest(self, instrument_id: str) -> Optional[IndicatorSnapshot]:
        docs = await self.col.find({"instrument_id": instrument_id}).sort("date", DESCENDING).limit(1).to_list(1)
        return IndicatorSnapshot(**docs[0]) if docs else None


class SnapshotRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["portfolio_snapshots"]

    async def upsert(self, snap: PortfolioSnapshot) -> PortfolioSnapshot:
        await self.col.update_one({"date": snap.date}, {"$set": snap.model_dump()}, upsert=True)
        return snap

    async def list_all(self, limit: int = 365) -> List[PortfolioSnapshot]:
        docs = await self.col.find({}).sort("date", ASCENDING).limit(limit).to_list(limit)
        return [PortfolioSnapshot(**d) for d in docs]


class AlertRepository:
    def __init__(self, db: Any) -> None:
        self.rules_col = db["alert_rules"]
        self.events_col = db["alert_events"]

    async def upsert_rule(self, rule: AlertRule) -> AlertRule:
        await self.rules_col.update_one(
            {"rule_id": rule.rule_id}, {"$set": rule.model_dump()}, upsert=True
        )
        return rule

    async def get_rule(self, rule_id: str) -> Optional[AlertRule]:
        doc = await self.rules_col.find_one({"rule_id": rule_id})
        return AlertRule(**doc) if doc else None

    async def list_rules(self, active_only: bool = False, instrument_id: Optional[str] = None) -> List[AlertRule]:
        filt: Dict[str, Any] = {}
        if active_only:
            filt["active"] = True
        if instrument_id:
            filt["instrument_id"] = instrument_id
        docs = await self.rules_col.find(filt).to_list(None)
        return [AlertRule(**d) for d in docs]

    async def delete_rule(self, rule_id: str) -> bool:
        res = await self.rules_col.delete_one({"rule_id": rule_id})
        return int(getattr(res, "deleted_count", 0)) > 0

    async def create_event(self, event: AlertEvent) -> AlertEvent:
        await self.events_col.insert_one(event.model_dump())
        return event

    async def update_event_delivery(
        self,
        event_id: str,
        status: DeliveryStatus,
        telegram_message_id: Optional[int] = None,
        error_reason: Optional[str] = None,
        retry_count: int = 0,
    ) -> None:
        update_doc: Dict[str, Any] = {
            "delivery_status": status.value,
            "retry_count": retry_count,
            "error_reason": error_reason,
        }
        if telegram_message_id is not None:
            update_doc["telegram_message_id"] = telegram_message_id
        if status == DeliveryStatus.SENT:
            update_doc["delivered_at"] = datetime.utcnow()
        await self.events_col.update_one({"event_id": event_id}, {"$set": update_doc})

    async def list_events(self, limit: int = 100) -> List[AlertEvent]:
        docs = await self.events_col.find({}).sort("triggered_at", DESCENDING).limit(limit).to_list(limit)
        return [AlertEvent(**d) for d in docs]

    async def list_pending_events(self) -> List[AlertEvent]:
        docs = await self.events_col.find(
            {"delivery_status": {"$in": [DeliveryStatus.PENDING.value, DeliveryStatus.FAILED.value]}}
        ).sort("triggered_at", ASCENDING).to_list(None)
        return [AlertEvent(**d) for d in docs]


class SyncMetadataRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["sync_metadata"]

    async def upsert(self, meta: SyncMetadata) -> SyncMetadata:
        await self.col.update_one({"sync_key": meta.sync_key}, {"$set": meta.model_dump()}, upsert=True)
        return meta

    async def get(self, sync_key: str) -> Optional[SyncMetadata]:
        doc = await self.col.find_one({"sync_key": sync_key})
        return SyncMetadata(**doc) if doc else None

    async def list_all(self) -> List[SyncMetadata]:
        docs = await self.col.find({}).sort("last_sync_at", DESCENDING).to_list(None)
        return [SyncMetadata(**d) for d in docs]


class BotStateRepository:
    def __init__(self, db: Any) -> None:
        self.col = db["bot_state"]

    async def get_or_create(self, chat_id: int) -> BotSettings:
        doc = await self.col.find_one({"chat_id": chat_id})
        if doc:
            return BotSettings(**doc)
        settings = BotSettings(chat_id=chat_id)
        await self.col.update_one({"chat_id": chat_id}, {"$set": settings.model_dump()}, upsert=True)
        return settings

    async def upsert(self, settings: BotSettings) -> BotSettings:
        settings.updated_at = datetime.utcnow()
        await self.col.update_one(
            {"chat_id": settings.chat_id}, {"$set": settings.model_dump()}, upsert=True
        )
        return settings

    async def list_all(self) -> List[BotSettings]:
        docs = await self.col.find({}).to_list(None)
        return [BotSettings(**d) for d in docs]
