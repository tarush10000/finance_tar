"""Drive the real Telegram bot (handlers, conversations, persistence) without Telegram.

A fake HTTP layer answers every Bot API call and records it, so we can send fake user updates
through `Application.process_update` and inspect exactly what the bot replied.
"""

import itertools
import json
import time
from typing import Any, Dict, List, Optional

from telegram import Bot, Update
from telegram.request import BaseRequest

from telegram_bot.bot import build_telegram_application

CHAT_ID = 4242
USER = {"id": CHAT_ID, "is_bot": False, "first_name": "Tester"}
CHAT = {"id": CHAT_ID, "type": "private", "first_name": "Tester"}


def _assert_valid_markdown(text: str) -> None:
    """Mimic Telegram's legacy-Markdown parser failures (unbalanced _ * ` entities)."""
    import re

    from telegram.error import BadRequest

    t = re.sub(r"\\.", "", text)          # drop backslash-escaped chars
    t = re.sub(r"`[^`]*`", "", t)             # code spans may contain anything
    if t.count("`") % 2 or t.count("*") % 2 or t.count("_") % 2:
        raise BadRequest("Can't parse entities: can't find end of the entity")


class FakeRequest(BaseRequest):
    def __init__(self, log: List[Dict[str, Any]]) -> None:
        self.log = log
        self._ids = itertools.count(1000)

    async def initialize(self) -> None: ...
    async def shutdown(self) -> None: ...

    @property
    def read_timeout(self) -> Optional[float]:
        return 5.0

    async def do_request(self, url, method, request_data=None, **kwargs):  # type: ignore[override]
        name = url.rsplit("/", 1)[-1]
        params = dict(request_data.parameters) if request_data else {}
        if name == "getMe":
            result: Any = {"id": 999, "is_bot": True, "first_name": "Bot", "username": "test_bot"}
        elif name in ("answerCallbackQuery", "setMyCommands", "deleteWebhook", "setWebhook"):
            result = True
        else:  # sendMessage / editMessageText / sendPhoto / sendDocument ...
            result = {
                "message_id": next(self._ids),
                "date": int(time.time()),
                "chat": CHAT,
                "from": {"id": 999, "is_bot": True, "first_name": "Bot", "username": "test_bot"},
                "text": params.get("text") or params.get("caption") or "",
            }
        if params.get("parse_mode") == "Markdown" and name in ("sendMessage", "editMessageText"):
            _assert_valid_markdown(params.get("text", ""))
        self.log.append({"method": name, **params})
        return 200, json.dumps({"ok": True, "result": result}).encode()


class BotSession:
    """Simulates one Telegram user talking to the bot.

    webhook_mode=True builds a brand-new Application for every update (exactly like the Vercel
    deployment), so wizard state must survive via MongoPersistence.
    """

    def __init__(self, webhook_mode: bool = False) -> None:
        self.webhook_mode = webhook_mode
        self.log: List[Dict[str, Any]] = []
        self._update_id = itertools.count(1)
        self._msg_id = itertools.count(1)
        self._app = None

    def _build(self):
        app = build_telegram_application("123:TEST", webhook_mode=self.webhook_mode)
        # swap in the fake transport
        app.bot._request = (FakeRequest(self.log), FakeRequest(self.log))  # type: ignore[attr-defined]
        return app

    async def _process(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        start = len(self.log)
        if self.webhook_mode:
            app = self._build()
            async with app:
                await app.process_update(Update.de_json(payload, app.bot))
        else:
            if self._app is None:
                self._app = self._build()
                await self._app.initialize()
            await self._app.process_update(Update.de_json(payload, self._app.bot))
        return self.log[start:]

    async def say(self, text: str) -> List[Dict[str, Any]]:
        entities = []
        if text.startswith("/"):
            cmd_len = len(text.split()[0])
            entities = [{"type": "bot_command", "offset": 0, "length": cmd_len}]
        msg = {
            "message_id": next(self._msg_id), "date": int(time.time()), "chat": CHAT, "from": USER,
            "text": text, "entities": entities,
        }
        return await self._process({"update_id": next(self._update_id), "message": msg})

    async def press(self, data: str) -> List[Dict[str, Any]]:
        msg = {"message_id": next(self._msg_id), "date": int(time.time()), "chat": CHAT,
               "from": {"id": 999, "is_bot": True, "first_name": "Bot"}, "text": "menu"}
        cb = {"id": str(next(self._update_id)), "from": USER, "chat_instance": "x", "message": msg, "data": data}
        return await self._process({"update_id": next(self._update_id), "callback_query": cb})

    async def close(self) -> None:
        if self._app is not None:
            await self._app.shutdown()


def texts(calls: List[Dict[str, Any]]) -> str:
    return "\n".join(str(c.get("text") or c.get("caption") or c["method"]) for c in calls if c["method"] != "answerCallbackQuery")


def buttons(calls: List[Dict[str, Any]]) -> List[str]:
    """All callback_data values offered in the replies."""
    out = []
    for c in calls:
        markup = c.get("reply_markup")
        if markup:
            markup = json.loads(markup) if isinstance(markup, str) else markup
            for row in markup.get("inline_keyboard", []):
                out.extend(b["callback_data"] for b in row if "callback_data" in b)
    return out
