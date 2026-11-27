"""Auditable Decimal-based transaction ledger and holdings position builder."""

from decimal import Decimal, ROUND_HALF_UP
from typing import List

from backend.app.models.schemas import (
    Holding,
    Instrument,
    Transaction,
    TransactionType,
)


def _q(val: Decimal, places: str = "0.0001") -> Decimal:
    return val.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def rebuild_holding_from_transactions(
    instrument: Instrument, transactions: List[Transaction]
) -> Holding:
    """Compute exact position, weighted average cost basis, realized P&L, dividends, and charges.

    Reversal records negate the effect of the transaction they reference, preserving audit trail.
    """
    reversed_ids = {
        tx.reversal_of_tx_id
        for tx in transactions
        if tx.transaction_type == TransactionType.REVERSAL and tx.reversal_of_tx_id
    }

    active_txs = sorted(
        [
            tx
            for tx in transactions
            if tx.transaction_type != TransactionType.REVERSAL and tx.tx_id not in reversed_ids
        ],
        key=lambda t: (t.date, t.created_at),
    )

    units = Decimal("0")
    cost_basis = Decimal("0")
    realized_pnl = Decimal("0")
    total_dividends = Decimal("0")
    total_charges = Decimal("0")

    for tx in active_txs:
        tx_units = tx.units_dec
        tx_price = tx.price_dec
        tx_charges = tx.charges_dec + tx.taxes_dec
        total_charges += tx_charges

        if tx.transaction_type in (TransactionType.BUY, TransactionType.SIP_ALLOTMENT):
            tx_cost = (tx_units * tx_price) + tx_charges
            units += tx_units
            cost_basis += tx_cost
        elif tx.transaction_type == TransactionType.SELL:
            if units > Decimal("0"):
                avg_cost = cost_basis / units
                sold_units = min(tx_units, units)
                sold_cost = avg_cost * sold_units
                proceeds = (sold_units * tx_price) - tx_charges
                realized_pnl += proceeds - sold_cost
                units -= sold_units
                cost_basis -= sold_cost
                if units == Decimal("0"):
                    cost_basis = Decimal("0")
        elif tx.transaction_type == TransactionType.DIVIDEND:
            total_dividends += tx.amount_dec - tx_charges

    avg_cost = (cost_basis / units) if units > Decimal("0") else Decimal("0")

    return Holding(
        instrument_id=instrument.id,
        instrument_type=instrument.type,
        symbol=instrument.scheme_code or instrument.symbol,
        name=instrument.company_name,
        total_units=str(_q(units)),
        avg_cost=str(_q(avg_cost)),
        total_invested=str(_q(cost_basis, "0.01")),
        realized_pnl=str(_q(realized_pnl, "0.01")),
        total_dividends=str(_q(total_dividends, "0.01")),
        total_charges=str(_q(total_charges, "0.01")),
    )
