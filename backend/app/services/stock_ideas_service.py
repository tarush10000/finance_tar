"""Stock ideas: a quality screen over the Nifty 100, built up in small chunks.

Fetching fundamentals for 100 companies takes a couple of minutes, which a chat reply (or a serverless request)
cannot wait for. So the universe is refreshed a few dozen names at a time, oldest first, by the nightly job or by
a button; results accumulate in MongoDB and the list simply gets better.
"""

import csv
import io
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx

from backend.app.analysis.stock_screen import rank_stocks
from backend.app.data_sources.yahoo_provider import YahooFinanceProvider

logger = logging.getLogger(__name__)

UNIVERSE_URL = "https://archives.nseindia.com/content/indices/ind_nifty100list.csv"
UNIVERSE_DAYS = 30
STALE_DAYS = 14  # a company's numbers change quarterly; refetch after two weeks


def parse_universe(text: str) -> List[Dict[str, str]]:
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        sym = (row.get("Symbol") or "").strip()
        if sym and (row.get("Series") or "EQ").strip() == "EQ":
            out.append({"symbol": sym.upper(), "name": (row.get("Company Name") or sym).strip(),
                        "industry": (row.get("Industry") or "").strip()})
    return out


class StockIdeasService:
    def __init__(self, db: Any, yahoo: Optional[YahooFinanceProvider] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.universe_col = db["stock_universe"]
        self.col = db["stock_fundamentals"]
        self.yahoo = yahoo or YahooFinanceProvider()
        self._transport = transport

    async def universe(self) -> List[Dict[str, str]]:
        doc = await self.universe_col.find_one({"_id": "nifty100"})
        if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(days=UNIVERSE_DAYS):
            return doc["stocks"]
        try:
            async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0 (compatible; investment-monitor)"},
                                         timeout=30.0, transport=self._transport) as c:
                r = await c.get(UNIVERSE_URL)
                r.raise_for_status()
            stocks = parse_universe(r.text)
        except Exception as exc:
            logger.info("Nifty 100 list unavailable: %s", exc)
            return doc["stocks"] if doc else []
        if stocks:
            await self.universe_col.update_one(
                {"_id": "nifty100"}, {"$set": {"_id": "nifty100", "at": datetime.utcnow(), "stocks": stocks}}, upsert=True
            )
        return stocks

    async def refresh_chunk(self, max_stocks: int = 25, budget_seconds: float = 40.0) -> Dict[str, int]:
        """Fetch fundamentals for the stocks that have none or the oldest, within a count and time budget."""
        stocks = await self.universe()
        have = {d["_id"]: d.get("at") for d in await self.col.find({}).to_list(None)}
        cutoff = datetime.utcnow() - timedelta(days=STALE_DAYS)
        todo = sorted(
            (s for s in stocks if have.get(s["symbol"]) is None or have[s["symbol"]] < cutoff),
            key=lambda s: have.get(s["symbol"]) or datetime.min,
        )[:max_stocks]
        done = failed = 0
        deadline = time.monotonic() + budget_seconds
        for s in todo:
            if time.monotonic() > deadline:
                break
            f = await self.yahoo.get_fundamentals(s["symbol"])
            if not f:
                failed += 1
                continue
            f.update(_id=s["symbol"], symbol=s["symbol"], name=f.get("name") or s["name"],
                     industry=s["industry"] or f.get("industry"), at=datetime.utcnow())
            await self.col.update_one({"_id": s["symbol"]}, {"$set": f}, upsert=True)
            done += 1
        return {"fetched": done, "failed": failed, "remaining": max(0, len([s for s in stocks if have.get(s["symbol"]) is None]) - done),
                "universe": len(stocks)}

    async def ideas(self, top: int = 10) -> Dict[str, Any]:
        docs = await self.col.find({}).to_list(None)
        out = rank_stocks(docs, top)
        out["universe"] = len(await self.universe())
        return out
