"""MongoDB Atlas connection manager with graceful in-memory fallback for testing."""

import logging
from typing import Any, Dict, List, Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from backend.app.config import get_settings

logger = logging.getLogger(__name__)


class InMemoryCollection:
    """Minimal async Mongo-compatible collection for tests and offline mode."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._docs: List[Dict[str, Any]] = []
        self._indexes: List[Any] = []

    def _match(self, doc: Dict[str, Any], filt: Optional[Dict[str, Any]]) -> bool:
        if not filt:
            return True
        for k, v in filt.items():
            if k == "$or":
                if not any(self._match(doc, sub) for sub in v):
                    return False
                continue
            val = doc.get(k)
            if isinstance(v, dict):
                if "$gte" in v and (val is None or val < v["$gte"]):
                    return False
                if "$lte" in v and (val is None or val > v["$lte"]):
                    return False
                if "$gt" in v and (val is None or val <= v["$gt"]):
                    return False
                if "$lt" in v and (val is None or val >= v["$lt"]):
                    return False
                if "$in" in v and val not in v["$in"]:
                    return False
                if "$regex" in v:
                    import re

                    flags = re.IGNORECASE if "i" in v.get("$options", "") else 0
                    if val is None or not re.search(v["$regex"], str(val), flags):
                        return False
            else:
                if val != v:
                    return False
        return True

    async def create_index(self, keys: Any, **kwargs: Any) -> str:
        self._indexes.append((keys, kwargs))
        return f"idx_{len(self._indexes)}"

    async def find_one(self, filt: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        for doc in self._docs:
            if self._match(doc, filt):
                return dict(doc)
        return None

    def find(self, filt: Optional[Dict[str, Any]] = None) -> "InMemoryCursor":
        matched = [dict(d) for d in self._docs if self._match(d, filt)]
        return InMemoryCursor(matched)

    async def insert_one(self, doc: Dict[str, Any]) -> Any:
        self._docs.append(dict(doc))
        return type("InsertResult", (), {"inserted_id": doc.get("_id")})()

    async def update_one(
        self, filt: Dict[str, Any], update: Dict[str, Any], upsert: bool = False
    ) -> Any:
        for i, doc in enumerate(self._docs):
            if self._match(doc, filt):
                if "$set" in update:
                    doc.update(update["$set"])
                if "$setOnInsert" in update:
                    pass
                self._docs[i] = doc
                return type("UpdateResult", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            if "$setOnInsert" in update:
                new_doc.update(update["$setOnInsert"])
            if "$set" in update:
                new_doc.update(update["$set"])
            self._docs.append(new_doc)
            return type("UpdateResult", (), {"matched_count": 0, "modified_count": 0, "upserted_id": new_doc.get("_id")})()
        return type("UpdateResult", (), {"matched_count": 0, "modified_count": 0})()

    async def delete_one(self, filt: Dict[str, Any]) -> Any:
        for i, doc in enumerate(self._docs):
            if self._match(doc, filt):
                self._docs.pop(i)
                return type("DeleteResult", (), {"deleted_count": 1})()
        return type("DeleteResult", (), {"deleted_count": 0})()

    async def delete_many(self, filt: Dict[str, Any]) -> Any:
        before = len(self._docs)
        self._docs = [d for d in self._docs if not self._match(d, filt)]
        return type("DeleteResult", (), {"deleted_count": before - len(self._docs)})()

    async def count_documents(self, filt: Optional[Dict[str, Any]] = None) -> int:
        return sum(1 for d in self._docs if self._match(d, filt))

    async def bulk_write(self, operations: List[Any], ordered: bool = False) -> Any:
        upserted = 0
        modified = 0
        for op in operations:
            res = await self.update_one(op._filter, op._doc, upsert=op._upsert)
            if getattr(res, "upserted_id", None) is not None:
                upserted += 1
            elif getattr(res, "modified_count", 0) > 0:
                modified += 1
        return type("BulkResult", (), {"upserted_count": upserted, "modified_count": modified})()


class InMemoryCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key_or_list: Any, direction: int = 1) -> "InMemoryCursor":
        if isinstance(key_or_list, list):
            for k, d in reversed(key_or_list):
                self._docs.sort(key=lambda x: (x.get(k) is None, x.get(k)), reverse=(d < 0))
        else:
            self._docs.sort(
                key=lambda x: (x.get(key_or_list) is None, x.get(key_or_list)),
                reverse=(direction < 0),
            )
        return self

    def skip(self, n: int) -> "InMemoryCursor":
        self._docs = self._docs[n:]
        return self

    def limit(self, n: int) -> "InMemoryCursor":
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length: Optional[int] = None) -> List[Dict[str, Any]]:
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class InMemoryDatabase:
    """In-memory database mimicking AsyncIOMotorDatabase."""

    def __init__(self) -> None:
        self._collections: Dict[str, InMemoryCollection] = {}

    def __getitem__(self, name: str) -> InMemoryCollection:
        if name not in self._collections:
            self._collections[name] = InMemoryCollection(name)
        return self._collections[name]


class DatabaseManager:
    """Manages MongoDB Atlas connection lifecycle."""

    def __init__(self) -> None:
        self.client: Optional[AsyncIOMotorClient] = None
        self.db: Any = None
        self.is_memory_fallback: bool = False
        self.last_error: Optional[str] = None

    async def connect(self) -> Any:
        settings = get_settings()
        self.last_error = None
        if not settings.is_mongo_configured:
            logger.warning(
                "MONGODB_URI is not set. Using in-memory database fallback (data will not persist across restarts)."
            )
            self.db = InMemoryDatabase()
            self.is_memory_fallback = True
            return self.db

        try:
            self.client = AsyncIOMotorClient(
                settings.mongodb_uri,
                serverSelectionTimeoutMS=5000,
            )
            await self.client.admin.command("ping")
            self.db = self.client[settings.mongodb_db_name]
            self.is_memory_fallback = False
            logger.info("Connected to MongoDB Atlas database: %s", settings.mongodb_db_name)
            return self.db
        except Exception as exc:
            logger.error("Failed to connect to MongoDB Atlas (%s). Falling back to memory.", exc)
            self.last_error = str(exc)
            self.client = None
            self.db = InMemoryDatabase()
            self.is_memory_fallback = True
            return self.db

    async def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None
            logger.info("MongoDB connection closed.")

    async def ping(self) -> bool:
        if self.is_memory_fallback:
            return False
        if self.client is None:
            return False
        try:
            await self.client.admin.command("ping")
            return True
        except Exception:
            return False


db_manager = DatabaseManager()


def get_database() -> Any:
    """Return active database instance, initializing memory fallback if needed."""
    if db_manager.db is None:
        db_manager.db = InMemoryDatabase()
        db_manager.is_memory_fallback = True
    return db_manager.db
