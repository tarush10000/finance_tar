"""Portfolio, transaction, SIP, and comparison application service."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from backend.app.calculations.indicators import (
    annualized_volatility,
    max_drawdown,
    sharpe_ratio,
    sortino_ratio,
)
from backend.app.calculations.ledger import rebuild_holding_from_transactions
from backend.app.calculations.returns import (
    calculate_absolute_return,
    calculate_cagr,
    calculate_rolling_returns,
    calculate_xirr,
)
from backend.app.database.repositories import (
    HoldingRepository,
    InstrumentRepository,
    SipRepository,
    SnapshotRepository,
    TransactionRepository,
)
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import (
    DataFreshness,
    Holding,
    InstalmentStatus,
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    SipFrequency,
    SipInstalment,
    SipSchedule,
    SipStatus,
    Transaction,
    TransactionType,
)
from backend.app.utils.market_calendar import today_ist


class PortfolioService:
    """Orchestrates ledger, holdings, valuation, SIPs, and comparisons."""

    def __init__(self, db: Any, data_service: Optional[MarketDataService] = None) -> None:
        self.db = db
        self.instruments = InstrumentRepository(db)
        self.transactions = TransactionRepository(db)
        self.holdings = HoldingRepository(db)
        self.sips = SipRepository(db)
        self.snapshots = SnapshotRepository(db)
        self.data_service = data_service or MarketDataService(db)

    async def record_transaction(
        self,
        instrument_id: str,
        tx_type: TransactionType,
        tx_date: str,
        units: Decimal,
        price_or_nav: Decimal,
        charges: Decimal = Decimal("0"),
        taxes: Decimal = Decimal("0"),
        notes: Optional[str] = None,
        source: str = "manual",
    ) -> Tuple[Transaction, Holding]:
        instrument = await self.instruments.get_by_id(instrument_id)
        if not instrument:
            raise ValueError(f"Instrument {instrument_id} not found")

        if tx_type == TransactionType.SELL:
            current = await self.holdings.get_by_instrument(instrument_id)
            held = Decimal(current.total_units) if current else Decimal("0")
            if units > held:
                raise ValueError(f"Cannot sell {units} units; only {held} held")

        amount = (units * price_or_nav).quantize(Decimal("0.01"))
        tx = Transaction(
            tx_id=f"tx_{uuid.uuid4().hex[:12]}",
            instrument_id=instrument_id,
            transaction_type=tx_type,
            date=tx_date,
            amount=str(amount),
            units=str(units),
            price_or_nav=str(price_or_nav),
            charges=str(charges),
            taxes=str(taxes),
            source=source,
            notes=notes,
        )
        await self.transactions.create(tx)
        all_txs = await self.transactions.list_by_instrument(instrument_id)
        holding = rebuild_holding_from_transactions(instrument, all_txs)
        await self.holdings.upsert(holding)
        return tx, holding

    async def reverse_transaction(self, tx_id: str, notes: Optional[str] = None) -> Tuple[Transaction, Holding]:
        orig = await self.transactions.get_by_id(tx_id)
        if not orig:
            raise ValueError(f"Transaction {tx_id} not found")
        instrument = await self.instruments.get_by_id(orig.instrument_id)
        if not instrument:
            raise ValueError(f"Instrument {orig.instrument_id} not found")

        rev = Transaction(
            tx_id=f"tx_{uuid.uuid4().hex[:12]}",
            instrument_id=orig.instrument_id,
            transaction_type=TransactionType.REVERSAL,
            date=today_ist().isoformat(),
            amount=orig.amount,
            units=orig.units,
            price_or_nav=orig.price_or_nav,
            source="reversal",
            notes=notes or f"Reversal of {tx_id}",
            reversal_of_tx_id=tx_id,
        )
        await self.transactions.create(rev)
        all_txs = await self.transactions.list_by_instrument(orig.instrument_id)
        holding = rebuild_holding_from_transactions(instrument, all_txs)
        await self.holdings.upsert(holding)
        return rev, holding

    async def get_portfolio_summary(self) -> Dict[str, Any]:
        holdings = await self.holdings.list_all()
        all_txs = await self.transactions.list_all()
        reversed_ids = {
            t.reversal_of_tx_id
            for t in all_txs
            if t.transaction_type == TransactionType.REVERSAL and t.reversal_of_tx_id
        }

        total_invested = 0.0
        current_value = 0.0
        realized_pnl = 0.0
        stocks_value = 0.0
        funds_value = 0.0
        prev_day_value = 0.0
        freshness_set = set()
        items: List[Dict[str, Any]] = []

        for h in holdings:
            units = float(h.total_units)
            invested = float(h.total_invested)
            realized_pnl += float(h.realized_pnl)
            if units <= 0:
                continue

            inst = await self.instruments.get_by_id(h.instrument_id)
            if not inst:
                continue

            quote = await self.data_service.get_latest_quote(inst)
            freshness_set.add(quote.freshness)
            ltp = quote.price if quote.price > 0 else float(h.avg_cost)
            mkt_val = units * ltp
            prev_val = units * (quote.prev_close if quote.prev_close else ltp)
            unrealized = mkt_val - invested
            ret_pct = calculate_absolute_return(invested, mkt_val)

            total_invested += invested
            current_value += mkt_val
            prev_day_value += prev_val
            if inst.type == InstrumentType.STOCK:
                stocks_value += mkt_val
            else:
                funds_value += mkt_val

            items.append(
                {
                    "instrument_id": h.instrument_id,
                    "type": inst.type.value,
                    "symbol": h.symbol,
                    "name": h.name,
                    "units": units,
                    "avg_cost": float(h.avg_cost),
                    "ltp": ltp,
                    "invested": round(invested, 2),
                    "current_value": round(mkt_val, 2),
                    "unrealized_pnl": round(unrealized, 2),
                    "return_pct": round(ret_pct, 2),
                    "freshness": quote.freshness.value,
                    "change_pct": quote.change_pct,
                }
            )

        unrealized_pnl = current_value - total_invested
        abs_ret_pct = calculate_absolute_return(total_invested, current_value)
        day_change_pct = (
            ((current_value - prev_day_value) / prev_day_value) * 100.0
            if prev_day_value > 0
            else 0.0
        )

        # Portfolio XIRR from dated cashflows
        cashflows: List[Tuple[date, float]] = []
        for tx in all_txs:
            if tx.transaction_type == TransactionType.REVERSAL or tx.tx_id in reversed_ids:
                continue
            dt = date.fromisoformat(tx.date)
            amt = float(tx.amount_dec + tx.charges_dec + tx.taxes_dec)
            if tx.transaction_type in (TransactionType.BUY, TransactionType.SIP_ALLOTMENT):
                cashflows.append((dt, -amt))
            elif tx.transaction_type in (TransactionType.SELL, TransactionType.DIVIDEND):
                cashflows.append((dt, float(tx.amount_dec - tx.charges_dec - tx.taxes_dec)))

        if current_value > 0 and cashflows:
            cashflows.append((today_ist(), current_value))
        xirr_val = calculate_xirr(cashflows)
        xirr_pct = round(xirr_val * 100.0, 2) if xirr_val is not None else None

        if DataFreshness.LIVE in freshness_set:
            overall_freshness = DataFreshness.LIVE.value
        elif DataFreshness.LAST_CLOSE in freshness_set:
            overall_freshness = DataFreshness.LAST_CLOSE.value
        elif DataFreshness.STALE in freshness_set:
            overall_freshness = DataFreshness.STALE.value
        else:
            overall_freshness = DataFreshness.UNAVAILABLE.value

        stocks_alloc = (stocks_value / current_value * 100.0) if current_value > 0 else 0.0
        funds_alloc = (funds_value / current_value * 100.0) if current_value > 0 else 0.0

        return {
            "as_of": today_ist().isoformat(),
            "data_status": overall_freshness,
            "current_value": round(current_value, 2),
            "net_invested": round(total_invested, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "realized_pnl": round(realized_pnl, 2),
            "return_pct": round(abs_ret_pct, 2),
            "xirr_pct": xirr_pct,
            "stocks_value": round(stocks_value, 2),
            "funds_value": round(funds_value, 2),
            "stocks_allocation_pct": round(stocks_alloc, 2),
            "funds_allocation_pct": round(funds_alloc, 2),
            "day_change_pct": round(day_change_pct, 2),
            "holdings": items,
        }

    async def save_daily_snapshot(self) -> PortfolioSnapshot:
        summary = await self.get_portfolio_summary()
        snap = PortfolioSnapshot(
            date=summary["as_of"],
            total_invested=summary["net_invested"],
            current_value=summary["current_value"],
            unrealized_pnl=summary["unrealized_pnl"],
            realized_pnl=summary["realized_pnl"],
            absolute_return_pct=summary["return_pct"],
            xirr_pct=summary["xirr_pct"],
            stocks_value=summary["stocks_value"],
            funds_value=summary["funds_value"],
        )
        return await self.snapshots.upsert(snap)

    async def create_sip(
        self,
        instrument_id: str,
        amount: Decimal,
        frequency: SipFrequency,
        day_of_month: int,
        start_date: str,
        end_date: Optional[str] = None,
        step_up_percent: float = 0.0,
    ) -> SipSchedule:
        inst = await self.instruments.get_by_id(instrument_id)
        if not inst:
            raise ValueError(f"Instrument {instrument_id} not found")
        sip = SipSchedule(
            sip_id=f"sip_{uuid.uuid4().hex[:10]}",
            instrument_id=instrument_id,
            scheme_name=inst.company_name,
            amount=str(amount),
            frequency=frequency,
            day_of_month=day_of_month,
            start_date=start_date,
            end_date=end_date,
            step_up_percent=step_up_percent,
        )
        return await self.sips.upsert(sip)

    async def record_sip_instalment(
        self,
        sip_id: str,
        scheduled_date: str,
        debit_date: str,
        allotment_date: str,
        nav: Decimal,
        amount: Optional[Decimal] = None,
    ) -> SipSchedule:
        sip = await self.sips.get_by_id(sip_id)
        if not sip:
            raise ValueError(f"SIP {sip_id} not found")
        inst_amount = amount if amount is not None else Decimal(sip.amount)
        units = (inst_amount / nav).quantize(Decimal("0.0001"))

        tx, _ = await self.record_transaction(
            instrument_id=sip.instrument_id,
            tx_type=TransactionType.SIP_ALLOTMENT,
            tx_date=allotment_date,
            units=units,
            price_or_nav=nav,
            notes=f"SIP {sip_id} instalment ({scheduled_date})",
            source="sip",
        )
        instalment = SipInstalment(
            instalment_id=f"inst_{uuid.uuid4().hex[:10]}",
            scheduled_date=scheduled_date,
            debit_date=debit_date,
            allotment_date=allotment_date,
            amount=str(inst_amount),
            nav=str(nav),
            units=str(units),
            status=InstalmentStatus.ALLOTTED,
            tx_id=tx.tx_id,
        )
        sip.instalments.append(instalment)
        return await self.sips.upsert(sip)

    async def set_sip_status(self, sip_id: str, status: SipStatus) -> SipSchedule:
        sip = await self.sips.get_by_id(sip_id)
        if not sip:
            raise ValueError(f"SIP {sip_id} not found")
        sip.status = status
        return await self.sips.upsert(sip)

    async def get_sip_summary(self, sip: SipSchedule) -> Dict[str, Any]:
        inst = await self.instruments.get_by_id(sip.instrument_id)
        quote = await self.data_service.get_latest_quote(inst) if inst else None
        latest_nav = quote.price if quote and quote.price > 0 else 0.0

        if sip.source == "zerodha":
            # Imported SIPs have no per-instalment records: report the whole fund holding instead.
            holding = await self.holdings.get_by_instrument(sip.instrument_id)
            units = float(holding.total_units) if holding else 0.0
            invested = float(holding.total_invested) if holding else 0.0
            value = units * latest_nav if latest_nav > 0 else invested
            return {
                "sip_id": sip.sip_id,
                "scheme_name": sip.scheme_name,
                "amount": float(sip.amount),
                "frequency": sip.frequency.value,
                "status": sip.status.value,
                "source": "zerodha",
                "from_holding": True,
                "allotted_count": sip.completed_instalments or 0,
                "missed_count": 0,
                "pending_count": 0,
                "total_contributed": round(invested, 2),
                "total_units": round(units, 4),
                "latest_nav": latest_nav,
                "current_value": round(value, 2),
                "return_pct": round(calculate_absolute_return(invested, value), 2) if invested > 0 else None,
                "next_instalment": sip.next_instalment,
                "xirr_pct": None,
            }

        allotted = [i for i in sip.instalments if i.status == InstalmentStatus.ALLOTTED]
        missed = [i for i in sip.instalments if i.status == InstalmentStatus.MISSED]
        pending = [i for i in sip.instalments if i.status in (InstalmentStatus.SCHEDULED, InstalmentStatus.PAID, InstalmentStatus.PENDING)]

        total_contrib = sum(float(i.amount) for i in allotted)
        total_units = sum(float(i.units or 0) for i in allotted)
        current_val = total_units * latest_nav if latest_nav > 0 else total_contrib

        cashflows: List[Tuple[date, float]] = [
            (date.fromisoformat(i.allotment_date or i.scheduled_date), -float(i.amount))
            for i in allotted
        ]
        if current_val > 0 and cashflows:
            cashflows.append((today_ist(), current_val))
        xirr_val = calculate_xirr(cashflows)

        return {
            "sip_id": sip.sip_id,
            "scheme_name": sip.scheme_name,
            "amount": float(sip.amount),
            "frequency": sip.frequency.value,
            "status": sip.status.value,
            "allotted_count": len(allotted),
            "missed_count": len(missed),
            "pending_count": len(pending),
            "total_contributed": round(total_contrib, 2),
            "total_units": round(total_units, 4),
            "latest_nav": latest_nav,
            "current_value": round(current_val, 2),
            "xirr_pct": round(xirr_val * 100.0, 2) if xirr_val is not None else None,
        }
