"""Alert evaluation engine with state machine, cooldown, and deduplication."""

import uuid
from datetime import datetime, timedelta
from typing import Any, List, Optional, Tuple

from backend.app.calculations.indicators import compute_indicator_snapshot
from backend.app.database.repositories import (
    AlertRepository,
    IndicatorRepository,
    InstrumentRepository,
    NavRepository,
    PriceRepository,
)
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import (
    AlertEvent,
    AlertRepeatMode,
    AlertRule,
    AlertRuleType,
    AlertState,
    DataFreshness,
    Instrument,
    InstrumentType,
)


class AlertEngine:
    """Evaluates active alert rules deterministically with anti-spam state machine."""

    def __init__(self, db: Any, data_service: Optional[MarketDataService] = None) -> None:
        self.db = db
        self.alerts = AlertRepository(db)
        self.instruments = InstrumentRepository(db)
        self.prices = PriceRepository(db)
        self.navs = NavRepository(db)
        self.indicators = IndicatorRepository(db)
        self.data_service = data_service or MarketDataService(db)

    def _is_in_cooldown(self, rule: AlertRule, now: datetime) -> bool:
        if rule.snoozed_until and now < rule.snoozed_until:
            return True
        if rule.state == AlertState.TRIGGERED:
            if rule.repeat_mode == AlertRepeatMode.ONCE:
                return True
            if rule.last_triggered_at:
                cooldown_end = rule.last_triggered_at + timedelta(hours=rule.cooldown_hours)
                if now < cooldown_end:
                    return True
        return False

    async def evaluate_rule(
        self, rule: AlertRule, now: Optional[datetime] = None
    ) -> Optional[AlertEvent]:
        """Evaluate a single rule. Returns an AlertEvent if newly triggered, else None."""
        if not rule.active:
            return None

        current_time = now or datetime.utcnow()
        inst = await self.instruments.get_by_id(rule.instrument_id)
        if not inst:
            return None

        quote = await self.data_service.get_latest_quote(inst)
        if quote.freshness == DataFreshness.UNAVAILABLE or quote.price <= 0:
            return None

        current_val = quote.price
        triggered, message, threshold_val = await self._check_condition(rule, inst, quote.price, quote.change_pct, quote.volume)

        rule.last_evaluated_value = current_val

        if not triggered:
            # Re-arm if condition cleared
            if rule.state == AlertState.TRIGGERED and rule.repeat_mode == AlertRepeatMode.COOLDOWN:
                rule.state = AlertState.ARMED
            await self.alerts.upsert_rule(rule)
            return None

        # Condition is true: check state machine / cooldown
        if self._is_in_cooldown(rule, current_time):
            await self.alerts.upsert_rule(rule)
            return None

        # Transition to TRIGGERED and persist event BEFORE delivery
        rule.state = AlertState.TRIGGERED
        rule.last_triggered_value = current_val
        rule.last_triggered_at = current_time
        if rule.repeat_mode == AlertRepeatMode.ONCE:
            rule.active = False
        await self.alerts.upsert_rule(rule)

        event = AlertEvent(
            event_id=f"evt_{uuid.uuid4().hex[:12]}",
            rule_id=rule.rule_id,
            instrument_id=rule.instrument_id,
            rule_type=rule.rule_type,
            triggered_value=current_val,
            threshold_value=threshold_val,
            message=message,
            triggered_at=current_time,
        )
        await self.alerts.create_event(event)
        return event

    async def _check_condition(
        self,
        rule: AlertRule,
        inst: Instrument,
        price: float,
        change_pct: Optional[float],
        volume: Optional[int],
    ) -> Tuple[bool, str, Optional[float]]:
        rt = rule.rule_type
        sym = inst.symbol

        if rt == AlertRuleType.PRICE_ABOVE and rule.threshold is not None:
            if price >= rule.threshold:
                return True, f"🔔 {sym} price ₹{price:,.2f} crossed above ₹{rule.threshold:,.2f}", rule.threshold

        elif rt == AlertRuleType.PRICE_BELOW and rule.threshold is not None:
            if price <= rule.threshold:
                return True, f"🔔 {sym} price ₹{price:,.2f} fell below ₹{rule.threshold:,.2f}", rule.threshold

        elif rt == AlertRuleType.DAILY_RISE and rule.threshold_percent is not None and change_pct is not None:
            if change_pct >= rule.threshold_percent:
                return True, f"📈 {sym} rose {change_pct:+.2f}% today (threshold +{rule.threshold_percent}%)", rule.threshold_percent

        elif rt == AlertRuleType.DAILY_FALL and rule.threshold_percent is not None and change_pct is not None:
            if change_pct <= -abs(rule.threshold_percent):
                return True, f"📉 {sym} fell {change_pct:+.2f}% today (threshold -{abs(rule.threshold_percent)}%)", rule.threshold_percent

        elif rt == AlertRuleType.NAV_MOVEMENT and rule.threshold_percent is not None and change_pct is not None:
            if abs(change_pct) >= abs(rule.threshold_percent):
                return True, f"📊 {sym} NAV moved {change_pct:+.2f}% (₹{price:,.4f})", rule.threshold_percent

        elif rt in (
            AlertRuleType.NEW_52W_HIGH,
            AlertRuleType.NEW_52W_LOW,
            AlertRuleType.NEAR_52W_HIGH,
            AlertRuleType.DRAWDOWN_FROM_PEAK,
            AlertRuleType.RSI_ABOVE,
            AlertRuleType.RSI_BELOW,
            AlertRuleType.MA_CROSSOVER,
        ):
            if inst.type == InstrumentType.STOCK:
                series = await self.prices.get_series(inst.id)
                dates = [p.date for p in series]
                closes = [p.close for p in series]
            else:
                series = await self.navs.get_series(inst.id)
                dates = [n.date for n in series]
                closes = [n.nav for n in series]

            if not closes:
                return False, "", None

            snap = compute_indicator_snapshot(inst.id, dates, closes)
            if not snap:
                return False, "", None

            if rt == AlertRuleType.NEW_52W_HIGH and snap.high_52w and price >= snap.high_52w:
                return True, f"🚀 {sym} hit 52-week high: ₹{price:,.2f}", snap.high_52w

            if rt == AlertRuleType.NEW_52W_LOW and snap.low_52w and price <= snap.low_52w:
                return True, f"⚠️ {sym} hit 52-week low: ₹{price:,.2f}", snap.low_52w

            if rt == AlertRuleType.NEAR_52W_HIGH and snap.high_52w:
                pct_away = ((snap.high_52w - price) / snap.high_52w) * 100.0
                thresh = rule.threshold_percent if rule.threshold_percent is not None else 3.0
                if 0 <= pct_away <= thresh:
                    return True, f"📍 {sym} is within {pct_away:.2f}% of 52W high (₹{snap.high_52w:,.2f})", thresh

            if rt == AlertRuleType.DRAWDOWN_FROM_PEAK and snap.high_52w and rule.threshold_percent is not None:
                dd_pct = ((snap.high_52w - price) / snap.high_52w) * 100.0
                if dd_pct >= rule.threshold_percent:
                    return True, f"🔻 {sym} drawdown {dd_pct:.2f}% from peak ₹{snap.high_52w:,.2f}", rule.threshold_percent

            if rt == AlertRuleType.RSI_ABOVE and snap.rsi_14 is not None and rule.threshold is not None:
                if snap.rsi_14 >= rule.threshold:
                    return True, f"📊 {sym} RSI(14) = {snap.rsi_14:.1f} (above {rule.threshold})", rule.threshold

            if rt == AlertRuleType.RSI_BELOW and snap.rsi_14 is not None and rule.threshold is not None:
                if snap.rsi_14 <= rule.threshold:
                    return True, f"📊 {sym} RSI(14) = {snap.rsi_14:.1f} (below {rule.threshold})", rule.threshold

            if rt == AlertRuleType.MA_CROSSOVER and snap.sma_20 and snap.sma_50:
                if snap.sma_20 > snap.sma_50:
                    return True, f"✨ {sym} SMA(20) ₹{snap.sma_20:,.2f} is above SMA(50) ₹{snap.sma_50:,.2f}", snap.sma_50

        return False, "", None

    async def evaluate_all_active(self) -> List[AlertEvent]:
        rules = await self.alerts.list_rules(active_only=True)
        events: List[AlertEvent] = []
        for rule in rules:
            ev = await self.evaluate_rule(rule)
            if ev:
                events.append(ev)
        return events

    async def snooze_rule(self, rule_id: str, hours: int = 24) -> Optional[AlertRule]:
        rule = await self.alerts.get_rule(rule_id)
        if not rule:
            return None
        rule.snoozed_until = datetime.utcnow() + timedelta(hours=hours)
        rule.state = AlertState.SNOOZED
        return await self.alerts.upsert_rule(rule)

    async def disable_rule(self, rule_id: str) -> Optional[AlertRule]:
        rule = await self.alerts.get_rule(rule_id)
        if not rule:
            return None
        rule.active = False
        return await self.alerts.upsert_rule(rule)
