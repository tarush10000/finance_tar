"""Partly cached NAV history must be backfilled for longer ranges, but only once per range."""

from datetime import date, timedelta

import pytest

from backend.app.database.connection import InMemoryDatabase
from backend.app.database.repositories import InstrumentRepository, NavRepository
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import FundNav, Instrument, InstrumentType
from backend.app.utils.market_calendar import latest_trading_day, today_ist


class CountingMfapi:
    name = "mfapi"

    def __init__(self, first_nav_date: str) -> None:
        self.first = first_nav_date  # the fund's real inception: nothing exists before this date
        self.calls = []

    async def get_historical(self, inst, start, end):
        self.calls.append((start, end))
        d, out = max(date.fromisoformat(start), date.fromisoformat(self.first)), []
        while d <= date.fromisoformat(end):
            out.append(FundNav(instrument_id=inst.id, date=d.isoformat(), nav=100 + d.toordinal() % 7, source="mfapi"))
            d += timedelta(days=1)
        return out


async def setup(first_nav_date: str, cached_days: int):
    db = InMemoryDatabase()
    inst = Instrument(_id="mf_1", type=InstrumentType.MUTUAL_FUND, symbol="1", scheme_code="1", company_name="T Fund")
    await InstrumentRepository(db).upsert(inst)
    end = latest_trading_day(today_ist() - timedelta(days=1))  # fresh enough that the staleness check passes
    cached = [FundNav(instrument_id="mf_1", date=(end - timedelta(days=i)).isoformat(), nav=100.0, source="mfapi")
              for i in range(cached_days)]
    await NavRepository(db).bulk_upsert(cached)
    mf = CountingMfapi(first_nav_date)
    return MarketDataService(db, mfapi_provider=mf), inst, mf


@pytest.mark.asyncio
async def test_backfills_older_history_when_a_longer_range_is_requested():
    svc, inst, mf = await setup("2010-01-01", cached_days=400)
    start = (today_ist() - timedelta(days=1825)).isoformat()
    navs, _, _ = await svc.get_historical_navs(inst, start, today_ist().isoformat())
    assert len(mf.calls) == 1 and mf.calls[0][0] == start
    assert navs[0].date <= (today_ist() - timedelta(days=1815)).isoformat()  # now really covers ~5 years
    await svc.get_historical_navs(inst, start, today_ist().isoformat())
    assert len(mf.calls) == 1  # satisfied now: no more fetching


@pytest.mark.asyncio
async def test_fund_younger_than_the_range_is_not_refetched_forever():
    inception = (today_ist() - timedelta(days=500)).isoformat()
    svc, inst, mf = await setup(inception, cached_days=400)
    start = (today_ist() - timedelta(days=1825)).isoformat()
    for _ in range(3):
        await svc.get_historical_navs(inst, start, today_ist().isoformat())
    assert len(mf.calls) == 1  # asked once, learned the fund starts later, remembered it

    # ...but asking for an even earlier start is a new question and is tried again
    older = (today_ist() - timedelta(days=3650)).isoformat()
    await svc.get_historical_navs(inst, older, today_ist().isoformat())
    assert len(mf.calls) == 2
