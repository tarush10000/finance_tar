"""Unit tests for Decimal transaction ledger, partial sales, reversals, and SIPs."""

from decimal import Decimal

import pytest

from backend.app.calculations.ledger import rebuild_holding_from_transactions
from backend.app.database.connection import InMemoryDatabase
from backend.app.models.schemas import Instrument, InstrumentType, SipFrequency, Transaction, TransactionType
from backend.app.services.portfolio_service import PortfolioService


def _make_stock() -> Instrument:
    return Instrument(
        _id="stock_nse_reliance",
        type=InstrumentType.STOCK,
        symbol="RELIANCE",
        exchange="NSE",
        company_name="Reliance Industries",
    )


def test_partial_sale_and_cost_basis():
    inst = _make_stock()
    txs = [
        Transaction(
            tx_id="tx1",
            instrument_id=inst.id,
            transaction_type=TransactionType.BUY,
            date="2026-01-01",
            amount="10000.00",
            units="10",
            price_or_nav="1000",
            charges="0",
        ),
        Transaction(
            tx_id="tx2",
            instrument_id=inst.id,
            transaction_type=TransactionType.BUY,
            date="2026-02-01",
            amount="12000.00",
            units="10",
            price_or_nav="1200",
            charges="0",
        ),
        Transaction(
            tx_id="tx3",
            instrument_id=inst.id,
            transaction_type=TransactionType.SELL,
            date="2026-03-01",
            amount="6500.00",
            units="5",
            price_or_nav="1300",
            charges="0",
        ),
    ]
    holding = rebuild_holding_from_transactions(inst, txs)
    # Avg cost of 20 units = 1100. Sold 5 @ 1300 -> Realized PnL = 5 * (1300 - 1100) = 1000
    assert Decimal(holding.total_units) == Decimal("15.0000")
    assert Decimal(holding.avg_cost) == Decimal("1100.0000")
    assert Decimal(holding.total_invested) == Decimal("16500.00")
    assert Decimal(holding.realized_pnl) == Decimal("1000.00")


def test_transaction_reversal_preserves_audit_trail():
    inst = _make_stock()
    txs = [
        Transaction(
            tx_id="tx1",
            instrument_id=inst.id,
            transaction_type=TransactionType.BUY,
            date="2026-01-01",
            amount="10000.00",
            units="10",
            price_or_nav="1000",
        ),
        Transaction(
            tx_id="tx2",
            instrument_id=inst.id,
            transaction_type=TransactionType.BUY,
            date="2026-01-02",
            amount="5000.00",
            units="5",
            price_or_nav="1000",
        ),
        Transaction(
            tx_id="tx_rev",
            instrument_id=inst.id,
            transaction_type=TransactionType.REVERSAL,
            date="2026-01-03",
            amount="5000.00",
            units="5",
            price_or_nav="1000",
            reversal_of_tx_id="tx2",
        ),
    ]
    holding = rebuild_holding_from_transactions(inst, txs)
    assert Decimal(holding.total_units) == Decimal("10.0000")
    assert Decimal(holding.total_invested) == Decimal("10000.00")


@pytest.mark.asyncio
async def test_sip_instalment_units_calculation():
    db = InMemoryDatabase()
    svc = PortfolioService(db)
    mf = Instrument(
        _id="mf_119551",
        type=InstrumentType.MUTUAL_FUND,
        symbol="119551",
        scheme_code="119551",
        company_name="Parag Parikh Flexi Cap Fund - Direct Growth",
        plan="Direct",
        option="Growth",
    )
    await svc.instruments.upsert(mf)
    sip = await svc.create_sip(
        instrument_id=mf.id,
        amount=Decimal("5000"),
        frequency=SipFrequency.MONTHLY,
        day_of_month=5,
        start_date="2026-01-05",
    )
    updated_sip = await svc.record_sip_instalment(
        sip_id=sip.sip_id,
        scheduled_date="2026-01-05",
        debit_date="2026-01-05",
        allotment_date="2026-01-06",
        nav=Decimal("100.00"),
    )
    assert len(updated_sip.instalments) == 1
    assert Decimal(updated_sip.instalments[0].units) == Decimal("50.0000")
    holding = await svc.holdings.get_by_instrument(mf.id)
    assert holding is not None
    assert Decimal(holding.total_units) == Decimal("50.0000")
