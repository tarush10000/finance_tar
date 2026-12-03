"""Debt fund shortlist: finds low-risk Direct-Growth debt funds from the big fund houses on MFapi, measures each from
its NAV history, and ranks them within category (see analysis/debt_screener.py for the rules).

Discovery is by "<fund house> <category> direct growth" searches because MFapi caps each search at ~15 results and
also lists many closed funds; the freshness and history checks weed those out.

A full pass takes 30-60 seconds, longer than a Vercel function may run, so the work is RESUMABLE: each call works for
a time budget, saves what it has measured, and the next call carries on. The finished list is cached for two days in
MongoDB and refreshed by the nightly job, so a user normally never waits for it.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx

from backend.app.analysis.debt_screener import (
    CATEGORY_TO_KIND,
    HISTORY_YEARS,
    KINDS,
    analyse_nav,
    build_result,
    is_direct_growth,
)
from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)

BASE = "https://api.mfapi.in"
CACHE_HOURS = 48
STALE_DAYS = 7
PROGRESS_HOURS = 12     # a half-finished pass older than this is thrown away and started again
CONCURRENCY = 12
BATCH = 12              # funds measured per round; progress is saved after each round
MAX_ATTEMPTS = 2        # give up on a single fund after this many failed requests
DEFAULT_BUDGET = 35.0   # seconds of work per call (Vercel allows 60 in total)
# the larger fund houses, as MFapi spells them in scheme names. Small or new houses are left out on purpose:
# a debt fund is only as safe as its borrowers, and size (liquidity) matters more here than in equity.
FUND_HOUSES = (
    "HDFC", "ICICI Prudential", "SBI", "Kotak", "Aditya Birla Sun Life", "Axis", "Nippon India", "UTI", "Mirae Asset",
    "DSP", "Bandhan", "Tata", "Franklin India", "Invesco India", "HSBC", "Edelweiss", "PGIM India", "Baroda BNP Paribas",
    "Sundaram", "Canara Robeco", "Union", "Bank of India",
)


class DebtPending(Exception):
    """The shortlist is still being gathered: `done` of `total` funds measured so far. Try again shortly."""

    def __init__(self, done: int, total: int) -> None:
        super().__init__(f"debt shortlist {done}/{total}")
        self.done, self.total = done, total


class DebtScreenerService:
    def __init__(self, db: Any, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.cache = db["debt_screen_cache"] if db is not None else None
        self._transport = transport
        self._memory_progress: Optional[Dict[str, Any]] = None  # used when there is no database

    # -- MFapi ----------------------------------------------------------
    async def _get(self, c: httpx.AsyncClient, sem: asyncio.Semaphore, path: str, **params: Any) -> Any:
        async with sem:
            for attempt in range(3):
                try:
                    r = await c.get(f"{BASE}{path}", params=params)
                    if r.status_code in (429, 502, 503, 504) and attempt < 2:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    r.raise_for_status()
                    return r.json()
                except (httpx.TransportError, httpx.HTTPStatusError, ValueError):
                    if attempt == 2:
                        return None
                    await asyncio.sleep(1.0 * (attempt + 1))
        return None

    async def _candidates(self, c: httpx.AsyncClient, sem: asyncio.Semaphore) -> Dict[int, str]:
        queries = [f"{house} {word} direct growth" for house in FUND_HOUSES for spec in KINDS.values()
                   for word in spec["words"]]
        found = await asyncio.gather(*[self._get(c, sem, "/mf/search", q=q) for q in queries])
        retry = [q for q, res in zip(queries, found) if res is None]  # None = the request failed (an empty list is fine)
        if retry:
            await asyncio.sleep(2.0)
            again = await asyncio.gather(*[self._get(c, sem, "/mf/search", q=q) for q in retry])
            found = [res for res in found if res is not None] + list(again)
        codes: Dict[int, str] = {}
        for res in found:
            for row in res or []:
                if is_direct_growth(row.get("schemeName", "")):
                    codes[int(row["schemeCode"])] = row["schemeName"]
        return codes

    async def _analyse(self, c: httpx.AsyncClient, sem: asyncio.Semaphore, code: int) -> Optional[Dict[str, Any]]:
        """None = not a usable fund; {'failed': True} = the request failed (try again); otherwise its measurements."""
        today = today_ist()
        start = today - timedelta(days=int(HISTORY_YEARS * 365.25) + 10)
        payload = await self._get(c, sem, f"/mf/{code}", startDate=start.isoformat(), endDate=today.isoformat())
        if payload is None:
            return {"failed": True, "code": code}
        if not payload.get("data"):
            return None
        kind = CATEGORY_TO_KIND.get((payload.get("meta") or {}).get("scheme_category"))
        stats = analyse_nav(payload["data"], today) if kind else None
        if not stats:
            return None
        return {"kind": kind, "code": code, "name": payload["meta"]["scheme_name"],
                "fund_house": payload["meta"].get("fund_house"), **stats}

    # -- saved progress -------------------------------------------------
    async def _load_progress(self) -> Optional[Dict[str, Any]]:
        doc = self._memory_progress if self.cache is None else await self.cache.find_one({"_id": "progress"})
        if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(hours=PROGRESS_HOURS):
            return doc
        return None

    async def _save_progress(self, state: Dict[str, Any]) -> None:
        state["at"] = datetime.utcnow()
        if self.cache is None:
            self._memory_progress = state
        else:
            await self.cache.update_one({"_id": "progress"}, {"$set": {**state, "_id": "progress"}}, upsert=True)

    async def _clear_progress(self) -> None:
        if self.cache is None:
            self._memory_progress = None
        else:
            await self.cache.delete_one({"_id": "progress"})

    async def progress(self) -> Optional[Dict[str, int]]:
        state = await self._load_progress()
        return {"done": len(state["done"]), "total": len(state["codes"])} if state else None

    # -- the work -------------------------------------------------------
    async def refresh(self, budget_seconds: float = DEFAULT_BUDGET) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """Work for up to `budget_seconds`, saving progress. Returns the finished {kind: [funds]} (and caches it), or
        None if more time is needed: call again and it carries on. Always does at least one round of work."""
        deadline = time.monotonic() + budget_seconds
        sem = asyncio.Semaphore(CONCURRENCY)
        state = await self._load_progress()
        async with httpx.AsyncClient(timeout=40.0, transport=self._transport) as c:
            if state is None:
                codes = await self._candidates(c, sem)
                if not codes:
                    return {k: [] for k in KINDS}  # MFapi isn't answering; the caller decides what to do
                state = {"codes": {str(k): v for k, v in codes.items()}, "done": {}, "fails": {}}
                await self._save_progress(state)
            todo = [int(code) for code in state["codes"] if code not in state["done"]]
            while todo:
                batch, todo = todo[:BATCH], todo[BATCH:]
                results = await asyncio.gather(*[self._analyse(c, sem, code) for code in batch])
                any_failed = False
                for code, res in zip(batch, results):
                    key = str(code)
                    if res and res.get("failed"):
                        any_failed = True
                        state["fails"][key] = state["fails"].get(key, 0) + 1
                        if state["fails"][key] >= MAX_ATTEMPTS:
                            state["done"][key] = None  # give up on this one fund rather than loop forever
                        else:
                            todo.append(code)
                    else:
                        state["done"][key] = res
                await self._save_progress(state)
                if time.monotonic() >= deadline:
                    break
                if any_failed:
                    await asyncio.sleep(2.0)  # MFapi throttles under load: breathe before the retries
        if len(state["done"]) < len(state["codes"]):
            return None

        by_kind: Dict[str, List[Dict[str, Any]]] = {k: [] for k in KINDS}
        for res in state["done"].values():
            if res:
                by_kind[res["kind"]].append(res)
        if self.cache is not None and any(by_kind.values()):
            await self.cache.update_one(
                {"_id": "debt"}, {"$set": {"_id": "debt", "at": datetime.utcnow(), "by_kind": by_kind}}, upsert=True
            )
        await self._clear_progress()
        return by_kind

    async def screen(self, budget_seconds: float = DEFAULT_BUDGET) -> Dict[str, Any]:
        """Ranked shortlist, from the cache when it is fresh. Raises DebtPending while it is still being gathered
        (with nothing old to show), or RuntimeError if MFapi returns nothing usable."""
        doc = await self.cache.find_one({"_id": "debt"}) if self.cache is not None else None
        if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(hours=CACHE_HOURS):
            return build_result(doc["by_kind"])
        old = doc if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(days=STALE_DAYS) else None
        by_kind = await self.refresh(budget_seconds)
        if by_kind is None:  # not finished yet
            if old:
                return build_result(old["by_kind"])  # show the last list while the new one is being gathered
            p = await self.progress() or {"done": 0, "total": 0}
            raise DebtPending(p["done"], p["total"])
        if not any(by_kind.values()):
            if old:
                return build_result(old["by_kind"])  # MFapi is struggling: a few days old beats nothing
            raise RuntimeError("MFapi returned no usable debt funds")
        return build_result(by_kind)
