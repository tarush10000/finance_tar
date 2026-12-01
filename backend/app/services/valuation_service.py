"""Index valuation (P/E) history, built from NSE's public daily "all indices" file.

NSE publishes https://archives.nseindia.com/content/indices/ind_close_all_DDMMYYYY.csv every trading day with
the closing level, P/E, P/B and dividend yield of every index. Files exist from about 2016. We keep one sample
a month (plus the latest day) in MongoDB so "is the market cheap or expensive compared with its own history?"
becomes a percentile instead of a guess.

P/E percentiles are only as good as the history behind them (~10 years for Nifty 50, ~9 for Midcap 150, ~8 for
Smallcap 250) and 2020's collapse in earnings pushed trailing P/E to unusual highs. Treat it as a gauge, not an oracle.
"""

import asyncio
import csv
import io
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.app.utils.market_calendar import today_ist

logger = logging.getLogger(__name__)

URL = "https://archives.nseindia.com/content/indices/ind_close_all_{d}.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; investment-monitor)"}
INDEX_KEYS: Dict[str, str] = {  # our key -> name used in the NSE file (lower-cased)
    "nifty50": "nifty 50",
    "next50": "nifty next 50",
    "midcap150": "nifty midcap 150",
    "smallcap250": "nifty smallcap 250",
    "nifty500": "nifty 500",
}
INDEX_LABELS = {
    "nifty50": "Nifty 50", "next50": "Nifty Next 50", "midcap150": "Nifty Midcap 150",
    "smallcap250": "Nifty Smallcap 250", "nifty500": "Nifty 500",
}
HISTORY_START = date(2016, 1, 1)
MIN_SAMPLES = 36  # three years of monthly points before we are willing to quote a percentile
PE_SANE = (5.0, 120.0)  # NSE's early files contain junk P/Es (e.g. 44,633 for Smallcap 250); ignore them


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def parse_indices_csv(text: str) -> Dict[str, Dict[str, Optional[float]]]:
    """{our_key: {'pe','pb','dy','close'}} for the indices we use. Empty if the text is not the CSV
    (NSE answers a missing day with an HTML 404 page)."""
    if not text.lstrip().lower().startswith("index name"):
        return {}
    wanted = {v: k for k, v in INDEX_KEYS.items()}
    out: Dict[str, Dict[str, Optional[float]]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        key = wanted.get((row.get("Index Name") or "").strip().lower())
        if key:
            out[key] = {
                "pe": _f(row.get("P/E")), "pb": _f(row.get("P/B")),
                "dy": _f(row.get("Div Yield")), "close": _f(row.get("Closing Index Value")),
            }
    return out


def percentile(value: float, history: List[float]) -> float:
    """Share of history below `value` (ties count half), 0-100."""
    below = sum(1 for h in history if h < value)
    equal = sum(1 for h in history if h == value)
    return (below + 0.5 * equal) / len(history) * 100.0


class ValuationService:
    def __init__(self, db: Any, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.col = db["valuation_history"]
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True, transport=self._transport)

    async def fetch_day(self, c: httpx.AsyncClient, d: date) -> Optional[Dict[str, Dict[str, Optional[float]]]]:
        try:
            r = await c.get(URL.format(d=d.strftime("%d%m%Y")))
        except httpx.HTTPError as exc:
            logger.info("NSE index file fetch failed for %s: %s", d, exc)
            return None
        if r.status_code != 200:
            return None
        return parse_indices_csv(r.text) or None

    async def _store(self, d: date, indices: Dict[str, Dict[str, Optional[float]]]) -> None:
        await self.col.update_one(
            {"_id": d.isoformat()}, {"$set": {"_id": d.isoformat(), "indices": indices}}, upsert=True
        )

    async def _first_available(self, c: httpx.AsyncClient, year: int, month: int) -> Optional[Tuple[date, dict]]:
        for day in range(1, 11):  # first trading day of the month (holidays/weekends push it out)
            try:
                d = date(year, month, day)
            except ValueError:
                break
            if d.weekday() >= 5 or d > today_ist():
                continue
            data = await self.fetch_day(c, d)
            if data:
                return d, data
        return None

    async def have_months(self) -> set:
        docs = await self.col.find({}).to_list(None)
        return {d["_id"][:7] for d in docs}

    async def ensure_history(self, budget_seconds: float = 40.0) -> Dict[str, int]:
        """Fetch any missing monthly samples since 2016 (newest first), within a time budget."""
        have = await self.have_months()
        today = today_ist()
        months: List[Tuple[int, int]] = []
        y, m = today.year, today.month
        while (y, m) >= (HISTORY_START.year, HISTORY_START.month):
            if f"{y:04d}-{m:02d}" not in have:
                months.append((y, m))
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        added = 0
        deadline = time.monotonic() + budget_seconds
        async with self._client() as c:
            sem = asyncio.Semaphore(5)

            async def one(ym: Tuple[int, int]) -> None:
                nonlocal added
                if time.monotonic() > deadline:
                    return
                async with sem:
                    got = await self._first_available(c, *ym)
                if got:
                    await self._store(*got)
                    added += 1

            await asyncio.gather(*(one(ym) for ym in months))
        return {"added": added, "missing_months": max(0, len(months) - added)}

    async def update_latest(self) -> Optional[date]:
        """Store the most recent available daily file (today's appears after the close)."""
        async with self._client() as c:
            for back in range(0, 6):
                d = today_ist() - timedelta(days=back)
                if d.weekday() >= 5:
                    continue
                data = await self.fetch_day(c, d)
                if data:
                    await self._store(d, data)
                    return d
        return None

    async def snapshot(self, key: str) -> Optional[Dict[str, Any]]:
        """Current P/E for an index with its percentile against monthly history."""
        docs = await self.col.find({}).to_list(None)
        series = sorted(
            (d["_id"], (d.get("indices") or {}).get(key) or {}) for d in docs if (d.get("indices") or {}).get(key)
        )
        pes = [(day, v["pe"]) for day, v in series if v.get("pe") and PE_SANE[0] <= v["pe"] <= PE_SANE[1]]
        if not pes:
            return None
        latest_day, current = pes[-1]
        by_month: Dict[str, float] = {}
        for day, pe in pes:
            by_month[day[:7]] = pe  # last sample of each month
        hist = list(by_month.values())
        ordered = sorted(hist)
        out = {
            "key": key, "label": INDEX_LABELS[key], "pe": current, "as_of": latest_day,
            "samples": len(hist), "since": min(by_month),
            "median": ordered[len(ordered) // 2], "low": ordered[0], "high": ordered[-1],
            "percentile": percentile(current, hist) if len(hist) >= MIN_SAMPLES else None,
        }
        last = series[-1][1]
        out["pb"], out["dy"] = last.get("pb"), last.get("dy")
        return out

    async def all_snapshots(self) -> Dict[str, Dict[str, Any]]:
        out = {}
        for key in INDEX_KEYS:
            snap = await self.snapshot(key)
            if snap:
                out[key] = snap
        return out
