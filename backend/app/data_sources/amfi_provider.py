"""AMFI reference data parser for mutual fund scheme validation."""

from typing import Any, Dict, List, Optional

import httpx

from backend.app.data_sources.mfapi_provider import parse_plan_and_option


class AmfiReferenceProvider:
    """Fetches and parses AMFI's official NAVAll.txt for scheme verification."""

    NAV_ALL_URL = "https://www.amfiindia.com/spages/NAVAll.txt"

    async def fetch_scheme_directory(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(self.NAV_ALL_URL)
            resp.raise_for_status()
            text = resp.text

        current_amc = ""
        current_category = ""
        results: List[Dict[str, Any]] = []
        q = (query or "").lower().strip()

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if ";" not in line:
                if "mutual fund" in line.lower():
                    current_amc = line
                elif "(" in line and ")" in line:
                    current_category = line
                continue

            parts = line.split(";")
            if len(parts) < 6 or not parts[0].isdigit():
                continue

            scheme_code = parts[0].strip()
            isin_growth = parts[1].strip()
            isin_reinvest = parts[2].strip()
            scheme_name = parts[3].strip()
            nav_str = parts[4].strip()
            nav_date = parts[5].strip()

            if q and q not in scheme_name.lower() and q not in scheme_code:
                continue

            plan, option = parse_plan_and_option(scheme_name)
            results.append(
                {
                    "scheme_code": scheme_code,
                    "scheme_name": scheme_name,
                    "amc": current_amc,
                    "category": current_category,
                    "plan": plan,
                    "option": option,
                    "isin_growth": isin_growth if isin_growth != "-" else None,
                    "isin_reinvest": isin_reinvest if isin_reinvest != "-" else None,
                    "nav": nav_str,
                    "nav_date": nav_date,
                }
            )
            if query and len(results) >= 30:
                break

        return results
