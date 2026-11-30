"""Expense ratios (TER) from AMFI's public "TER of MF Schemes" data.

AMFI publishes Direct and Regular TER side by side for every scheme, but the feed holds one row per
scheme per day (~57,000 rows a month market-wide). We download one AMC at a time as an Excel file
(one request, ~100 KB), keep the newest row per scheme and cache the result in MongoDB for ~3 weeks.
"""

import difflib
import io
import logging
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

BASE = "https://www.amfiindia.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; investment-monitor)",
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{BASE}/ter-of-mf-schemes",
}
CACHE_DAYS = 20
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_XLSX_COLUMNS = {  # header text -> field name used by latest_per_scheme
    "scheme name": "Scheme_Name",
    "scheme category": "SchemeCat_Desc",
    "ter date": "TER_Date",
    "regular plan - total ter (%)": "R_TER",
    "direct plan - total ter (%)": "D_TER",
}


def parse_ter_xlsx(content: bytes) -> List[Dict[str, Any]]:
    """Read AMFI's TER spreadsheet (plain XLSX, inline strings) without any extra dependency."""
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        sheet = next(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
        root = ET.fromstring(z.read(sheet))
    rows: List[Dict[str, str]] = []
    for row in root.findall(".//m:sheetData/m:row", _XLSX_NS):
        cells: Dict[str, str] = {}
        for c in row.findall("m:c", _XLSX_NS):
            col = "".join(ch for ch in c.get("r", "") if ch.isalpha())
            v = c.find("m:v", _XLSX_NS)
            text = v.text if v is not None else (c.findtext("m:is/m:t", default="", namespaces=_XLSX_NS))
            if text is not None:
                cells[col] = text
        if cells:
            rows.append(cells)
    if not rows:
        return []
    fields = {col: _XLSX_COLUMNS[h.strip().lower()] for col, h in rows[0].items() if h.strip().lower() in _XLSX_COLUMNS}
    if len(fields) < len(_XLSX_COLUMNS):
        raise ValueError("AMFI TER spreadsheet layout changed")
    out: List[Dict[str, Any]] = []
    for cells in rows[1:]:
        rec = {fields[col]: val for col, val in cells.items() if col in fields}
        if not rec.get("Scheme_Name"):
            continue
        try:  # Excel serial date -> ISO date (sorts correctly as text)
            rec["TER_Date"] = (datetime(1899, 12, 30) + timedelta(days=float(rec["TER_Date"]))).date().isoformat()
        except (KeyError, ValueError):
            rec["TER_Date"] = ""
        out.append(rec)
    return out


_STOPWORDS = re.compile(r"\b(direct|regular|plan|growth|idcw|dividend|option|payout|reinvestment|monthly|annual|bonus)\b|[-()]", re.I)


def normalize_scheme_name(name: str) -> str:
    """'Parag Parikh Flexi Cap Fund - Direct Plan - Growth' -> 'parag parikh flexi cap fund'."""
    return re.sub(r"\s+", " ", _STOPWORDS.sub(" ", name)).strip().lower()


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def latest_per_scheme(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Newest TER row per scheme, keyed by normalized scheme name."""
    best: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        name = normalize_scheme_name(str(r.get("Scheme_Name", "")))
        if not name:
            continue
        if name not in best or str(r.get("TER_Date", "")) > str(best[name].get("date", "")):
            best[name] = {
                "name": r.get("Scheme_Name"),
                "category": r.get("SchemeCat_Desc"),
                "direct_ter": _num(r.get("D_TER")),
                "regular_ter": _num(r.get("R_TER")),
                "date": str(r.get("TER_Date", ""))[:10],
            }
    return best


_NOISE_WORDS = {"fund", "scheme", "the", "of", "and", "&"}


def _word_set(name: str) -> frozenset:
    return frozenset(w for w in re.split(r"[^a-z0-9]+", name.lower()) if w and w not in _NOISE_WORDS)


def pick_scheme(schemes: Dict[str, Dict[str, Any]], scheme_name: str) -> Optional[Dict[str, Any]]:
    """Match an MFapi scheme name to an AMFI row. Deliberately strict: a wrong expense ratio is worse
    than a missing one ("Nifty 50 Index" must never match "Nifty Next 50 Index").

    Accepts the same set of words in any order, or a near-identical spelling ("flexi cap" / "flexicap")
    with identical numbers. Subsets are never accepted.
    """
    want = normalize_scheme_name(scheme_name)
    if want in schemes:
        return schemes[want]
    want_words = _word_set(want)
    for key, row in schemes.items():
        if _word_set(key) == want_words:
            return row
    want_nums = {w for w in want_words if any(ch.isdigit() for ch in w)}
    squeeze = lambda s: re.sub(r"[^a-z0-9]", "", s)  # noqa: E731
    for key, row in schemes.items():
        key_nums = {w for w in _word_set(key) if any(ch.isdigit() for ch in w)}
        if key_nums == want_nums and difflib.SequenceMatcher(None, squeeze(want), squeeze(key)).ratio() >= 0.96:
            return row
    return None


class AmfiTerProvider:
    def __init__(self, db: Any = None, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.cache = db["ter_cache"] if db is not None else None
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=BASE, headers=HEADERS, timeout=40.0, follow_redirects=True,
                                 transport=self._transport)

    async def _get_json(self, c: httpx.AsyncClient, path: str, params: Optional[dict] = None) -> Any:
        r = await c.get(path, params=params)
        r.raise_for_status()
        return r.json()

    async def _amc_names(self) -> Dict[str, str]:
        if self.cache is not None:
            doc = await self.cache.find_one({"_id": "amc_list"})
            if doc and doc.get("fetched_at") and doc["fetched_at"] > datetime.utcnow() - timedelta(days=CACHE_DAYS):
                return {a["name"]: a["id"] for a in doc.get("amcs", [])}
        async with self._client() as c:
            amcs = await self._get_json(c, "/api/populate-mf")
        names = {str(a["mfName"]).lower(): str(a["mfId"]) for a in amcs}
        if self.cache is not None and names:
            await self.cache.update_one(
                {"_id": "amc_list"},
                {"$set": {"_id": "amc_list", "fetched_at": datetime.utcnow(),
                          "amcs": [{"name": n, "id": i} for n, i in names.items()]}},
                upsert=True,
            )
        return names

    async def amc_id(self, fund_house: str) -> Optional[str]:
        names = await self._amc_names()
        if fund_house.lower() in names:
            return names[fund_house.lower()]
        want = fund_house.lower().replace("mutual fund", "").strip()
        for n, i in names.items():
            if want and re.search(rf"\b{re.escape(want)}\b", n):
                return i
        close = difflib.get_close_matches(fund_house.lower(), list(names), n=1, cutoff=0.6)
        return names[close[0]] if close else None

    async def _latest_month(self, c: httpx.AsyncClient) -> Optional[str]:
        now = datetime.utcnow()
        fy = now.year if now.month >= 4 else now.year - 1
        for year in (f"{fy}-{fy + 1}", f"{fy - 1}-{fy}"):
            months = await self._get_json(c, "/api/populate-ter-month", {"year": year})
            if months:
                return months[0]["MonthNumber"]
        return None

    async def _fetch_amc(self, amc_id: str) -> Optional[Dict[str, Dict[str, Any]]]:
        """All schemes of one AMC from a single Excel download (the JSON feed needs a request per 100
        rows and AMFI rate-limits that). Returns None on any failure so nothing partial is ever cached."""
        try:
            async with self._client() as c:
                month = await self._latest_month(c)
                if not month:
                    return None
                r = await c.get(
                    "/api/populate-te-rdata-revised",
                    params={"MF_ID": amc_id, "Month": month, "strCat": "-1", "strType": "-1", "excel": "true"},
                )
                r.raise_for_status()
            rows = parse_ter_xlsx(r.content)
        except Exception as exc:
            logger.info("AMFI TER fetch failed for AMC %s: %s", amc_id, exc)
            return None
        return latest_per_scheme(rows) if rows else None

    async def _cached(self, amc_id: str) -> Optional[Dict[str, Dict[str, Any]]]:
        if self.cache is None:
            return None
        doc = await self.cache.find_one({"_id": amc_id})
        if doc and doc.get("fetched_at") and doc["fetched_at"] > datetime.utcnow() - timedelta(days=CACHE_DAYS):
            # stored as a list: scheme names can contain '.', which is unsafe as a Mongo key
            return {s["key"]: {k: v for k, v in s.items() if k != "key"} for s in doc.get("schemes", [])}
        return None

    async def schemes_for(self, fund_house: str) -> Dict[str, Dict[str, Any]]:
        amc_id = await self.amc_id(fund_house)
        if not amc_id:
            return {}
        cached = await self._cached(amc_id)
        if cached is not None:
            return cached
        schemes = await self._fetch_amc(amc_id) or {}
        if self.cache is not None and schemes:  # incomplete fetches return {} and are retried next time
            await self.cache.update_one(
                {"_id": amc_id},
                {"$set": {
                    "_id": amc_id,
                    "fetched_at": datetime.utcnow(),
                    "schemes": [{"key": k, **v} for k, v in schemes.items()],
                }},
                upsert=True,
            )
        return schemes

    async def lookup(self, fund_house: Optional[str], scheme_name: str) -> Optional[Dict[str, Any]]:
        """{'direct_ter','regular_ter','date','category','name'} for a scheme, or None if not found."""
        if not fund_house:
            return None
        try:
            return pick_scheme(await self.schemes_for(fund_house), scheme_name)
        except Exception as exc:
            logger.info("AMFI TER lookup failed for %s: %s", scheme_name, exc)
            return None
