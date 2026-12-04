"""AMFI's fund-performance feed: every scheme in a category with AUM, Direct-plan returns for 1/3/5/10 years,
the official benchmark's total-return (TRI) numbers and information ratios, in one request.

That is what makes a screener cheap: the alternative is downloading each fund's NAV history separately.
"""

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx

from backend.app.utils.market_calendar import latest_trading_day, today_ist

logger = logging.getLogger(__name__)

BASE = "https://www.amfiindia.com/gateway/pollingsebi"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; investment-monitor)",
    "Referer": "https://www.amfiindia.com/otherdata/fund-performance",
    "Content-Type": "application/json",
    "Accept": "application/json",
}
CACHE_HOURS = 20
STALE_DAYS = 30  # if AMFI is down, a saved copy up to this old is better than an error
_FIELDS = {  # short name -> AMFI field stem (suffix Direct / Regular is added)
    "r1": "return1Year", "r3": "return3Year", "r5": "return5Year", "r10": "return10Year",
    "ir3": "ir3Yr", "ir5": "ir5Yr", "nav": "nav",
}
_BENCH = {"b1": "return1YearBenchmark", "b3": "return3YearBenchmark", "b5": "return5YearBenchmark",
          "b10": "return10YearBenchmark"}


def compact(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep only the fields we use. Direct-plan figures when the scheme has a Direct plan; ETFs have a single
    price and AMFI files it under 'Regular', so use that and flag the row (`single_plan`)."""
    out = []
    for r in rows:
        direct = r.get("navDirect") is not None
        if not direct and r.get("navRegular") is None:
            continue
        suffix = "Direct" if direct else "Regular"
        rec: Dict[str, Any] = {k: r.get(stem + suffix) for k, stem in _FIELDS.items()}
        rec.update({k: r.get(f) for k, f in _BENCH.items()})
        rec.update(name=r.get("schemeName"), benchmark=r.get("benchmark"), aum=r.get("dailyAUM"), single_plan=not direct)
        if rec["name"]:
            out.append(rec)
    return out


class AmfiPerformanceProvider:
    def __init__(self, db: Any = None, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.cache = db["performance_cache"] if db is not None else None
        self._transport = transport
        self.stale_since: Optional[datetime] = None  # set when the last fetch had to use an old saved copy

    async def _post(self, c: httpx.AsyncClient, category: int, sub_category: int, report_date: str) -> Any:
        """One request, retrying AMFI's occasional 429/5xx and dropped connections a couple of times."""
        for attempt in range(4):
            try:
                r = await c.post(
                    f"{BASE}/api/amfi/fundperformance",
                    json={"maturityType": 1, "category": category, "subCategory": sub_category,
                          "mfid": 0, "reportDate": report_date},
                )
            except httpx.TransportError:
                if attempt == 3:
                    raise
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (429, 502, 503, 504) and attempt < 3:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json().get("data")
        return None

    async def fetch(self, category: int, sub_category: int) -> List[Dict[str, Any]]:
        """Compact rows for one AMFI sub-category (cached ~a day). Raises on network failure."""
        key = f"{category}:{sub_category}"
        self.stale_since = None
        doc = await self.cache.find_one({"_id": key}) if self.cache is not None else None
        if doc and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(hours=CACHE_HOURS):
            return doc["rows"]
        rows: List[Dict[str, Any]] = []
        failure: Optional[Exception] = None
        try:
            # the newest day is published progressively (a partial list, missing whole fund groups), so start 2 days back
            d = latest_trading_day(today_ist() - timedelta(days=2))
            async with httpx.AsyncClient(headers=HEADERS, timeout=60.0, transport=self._transport) as c:
                for _ in range(5):  # AMFI publishes with a lag: walk back to the latest date that has data
                    data = await self._post(c, category, sub_category, d.strftime("%d-%b-%Y"))
                    rows = compact(data if isinstance(data, list) else [])
                    if rows:
                        break
                    d = latest_trading_day(d - timedelta(days=1))
        except (httpx.HTTPError, ValueError) as exc:
            failure = exc
        if not rows and doc and doc.get("rows") and doc.get("at") and doc["at"] > datetime.utcnow() - timedelta(days=STALE_DAYS):
            logger.warning("AMFI performance feed unavailable (%s); using the copy saved %s", failure or "no data", doc["at"])
            self.stale_since = doc["at"]
            return doc["rows"]
        if failure is not None:
            raise failure
        if self.cache is not None and rows:
            await self.cache.update_one(
                {"_id": key}, {"$set": {"_id": key, "at": datetime.utcnow(), "rows": rows}}, upsert=True
            )
        return rows
