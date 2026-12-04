"""Fund screener service: AMFI performance data -> ranked shortlist, with "you already hold this" marks."""

from typing import Any, Dict, Optional

from backend.app.analysis.fund_screener import SCREENS, run_screen
from backend.app.data_sources.amfi_performance import AmfiPerformanceProvider
from backend.app.data_sources.amfi_ter import _word_set, normalize_scheme_name
from backend.app.database.repositories import HoldingRepository, InstrumentRepository


class ScreenerService:
    def __init__(self, db: Any, provider: Optional[AmfiPerformanceProvider] = None) -> None:
        self.db = db
        self.provider = provider or AmfiPerformanceProvider(db)

    async def _held_name_sets(self) -> list:
        sets = []
        repo = InstrumentRepository(self.db)
        for h in await HoldingRepository(self.db).list_all():
            if float(h.total_units) > 0:
                inst = await repo.get_by_id(h.instrument_id)
                if inst:
                    sets.append(_word_set(normalize_scheme_name(inst.company_name)))
        return sets

    async def screen(self, key: str) -> Dict[str, Any]:
        spec = SCREENS[key]
        rows = await self.provider.fetch(spec["cat"], spec["sub"])
        result = run_screen(key, rows)
        held = await self._held_name_sets()
        for pick in result["picks"]:
            pick["held"] = _word_set(normalize_scheme_name(pick["name"])) in held
        result["empty"] = not rows
        result["stale_since"] = self.provider.stale_since.date().isoformat() if self.provider.stale_since else None
        return result
