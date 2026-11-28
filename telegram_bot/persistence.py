"""MongoDB-backed python-telegram-bot persistence.

Vercel serverless handles each webhook request in a fresh process/Application, so in-memory
ConversationHandler state and `user_data` would be lost between wizard steps. This persists just
those two things (wizard state + wizard data) in the `ptb_state` collection.
"""

import copy
from typing import Any, Callable, Dict, Optional

from telegram.ext import BasePersistence, PersistenceInput
from telegram.ext._utils.types import CDCData, ConversationDict, ConversationKey


def _key(key: ConversationKey) -> str:
    return ":".join(str(k) for k in key)


def _unkey(raw: str) -> ConversationKey:
    return tuple(int(p) if p.lstrip("-").isdigit() else p for p in raw.split(":"))


class MongoPersistence(BasePersistence):
    def __init__(self, get_db: Callable[[], Any]) -> None:
        super().__init__(
            store_data=PersistenceInput(bot_data=False, chat_data=False, user_data=True, callback_data=False)
        )
        self._get_db = get_db

    @property
    def _col(self) -> Any:
        return self._get_db()["ptb_state"]

    # ---- conversations ------------------------------------------------
    async def get_conversations(self, name: str) -> ConversationDict:
        out: Dict[Any, Any] = {}
        for doc in await self._col.find({"kind": "conv", "name": name}).to_list(None):
            out[_unkey(doc["key"])] = doc["state"]
        return out

    async def update_conversation(
        self, name: str, key: ConversationKey, new_state: Optional[object]
    ) -> None:
        flt = {"kind": "conv", "name": name, "key": _key(key)}
        if new_state is None:
            await self._col.delete_one(flt)
        else:
            await self._col.update_one(flt, {"$set": {**flt, "state": new_state}}, upsert=True)

    # ---- user data ----------------------------------------------------
    async def get_user_data(self) -> Dict[int, Dict[Any, Any]]:
        out: Dict[int, Dict[Any, Any]] = {}
        for doc in await self._col.find({"kind": "user"}).to_list(None):
            out[int(doc["user_id"])] = copy.deepcopy(doc.get("data", {}))
        return out

    async def update_user_data(self, user_id: int, data: Dict[Any, Any]) -> None:
        flt = {"kind": "user", "user_id": user_id}
        await self._col.update_one(flt, {"$set": {**flt, "data": copy.deepcopy(dict(data))}}, upsert=True)

    async def drop_user_data(self, user_id: int) -> None:
        await self._col.delete_one({"kind": "user", "user_id": user_id})

    async def refresh_user_data(self, user_id: int, user_data: Dict[Any, Any]) -> None:
        doc = await self._col.find_one({"kind": "user", "user_id": user_id})
        if doc:
            fresh = copy.deepcopy(doc.get("data", {}))
            user_data.clear()
            user_data.update(fresh)

    # ---- unused stores --------------------------------------------------
    async def get_bot_data(self) -> Dict[Any, Any]:
        return {}

    async def update_bot_data(self, data: Dict[Any, Any]) -> None:
        return None

    async def refresh_bot_data(self, bot_data: Dict[Any, Any]) -> None:
        return None

    async def get_chat_data(self) -> Dict[int, Dict[Any, Any]]:
        return {}

    async def update_chat_data(self, chat_id: int, data: Dict[Any, Any]) -> None:
        return None

    async def drop_chat_data(self, chat_id: int) -> None:
        return None

    async def refresh_chat_data(self, chat_id: int, chat_data: Dict[Any, Any]) -> None:
        return None

    async def get_callback_data(self) -> Optional[CDCData]:
        return None

    async def update_callback_data(self, data: CDCData) -> None:
        return None

    async def flush(self) -> None:
        return None
