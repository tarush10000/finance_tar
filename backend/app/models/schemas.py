"""Pydantic schemas and domain models for Investment Monitor."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class InstrumentType(str, Enum):
    STOCK = "stock"
    MUTUAL_FUND = "mutual_fund"


class DataFreshness(str, Enum):
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    LAST_CLOSE = "LAST_CLOSE"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"


class TransactionType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    SIP_ALLOTMENT = "SIP_ALLOTMENT"
    DIVIDEND = "DIVIDEND"
    CHARGES = "CHARGES"
    REVERSAL = "REVERSAL"


class SipFrequency(str, Enum):
    MONTHLY = "MONTHLY"
    WEEKLY = "WEEKLY"
    QUARTERLY = "QUARTERLY"


class SipStatus(str, Enum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


class InstalmentStatus(str, Enum):
    SCHEDULED = "SCHEDULED"
    PAID = "PAID"
    ALLOTTED = "ALLOTTED"
    MISSED = "MISSED"
    PENDING = "PENDING"


class AlertRuleType(str, Enum):
    PRICE_ABOVE = "price_above"
    PRICE_BELOW = "price_below"
    DAILY_RISE = "daily_rise"
    DAILY_FALL = "daily_fall"
    NEW_52W_HIGH = "new_52w_high"
    NEW_52W_LOW = "new_52w_low"
    NEAR_52W_HIGH = "near_52w_high"
    DRAWDOWN_FROM_PEAK = "drawdown_from_peak"
    MA_CROSSOVER = "ma_crossover"
    RSI_ABOVE = "rsi_above"
    RSI_BELOW = "rsi_below"
    VOLUME_ANOMALY = "volume_anomaly"
    NAV_MOVEMENT = "nav_movement"
    BENCHMARK_UNDERPERFORMANCE = "benchmark_underperformance"
    NEW_NAV_AVAILABLE = "new_nav_available"
    SIP_INSTALMENT_MISSING = "sip_instalment_missing"


class AlertFrequency(str, Enum):
    MARKET_SESSION = "MARKET_SESSION"
    DAILY_CLOSE = "DAILY_CLOSE"


class AlertRepeatMode(str, Enum):
    ONCE = "ONCE"
    COOLDOWN = "COOLDOWN"


class AlertState(str, Enum):
    ARMED = "ARMED"
    TRIGGERED = "TRIGGERED"
    SNOOZED = "SNOOZED"


class DeliveryStatus(str, Enum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class Instrument(BaseModel):
    id: str = Field(alias="_id")
    type: InstrumentType
    symbol: str
    exchange: Optional[str] = None
    company_name: str
    scheme_code: Optional[str] = None
    amc: Optional[str] = None
    category: Optional[str] = None
    plan: Optional[str] = None  # Direct / Regular
    option: Optional[str] = None  # Growth / IDCW
    currency: str = "INR"
    provider_symbols: Dict[str, str] = Field(default_factory=dict)
    active: bool = True
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    model_config = {"populate_by_name": True}


class DailyPrice(BaseModel):
    instrument_id: str
    date: str  # YYYY-MM-DD
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    adjusted_close: Optional[float] = None
    source: str
    retrieved_at: datetime = Field(default_factory=datetime.utcnow)
    raw_data: Optional[Dict[str, Any]] = None

    @field_validator("high")
    @classmethod
    def validate_high(cls, v: float, info: Any) -> float:
        if v <= 0:
            raise ValueError("High price must be positive")
        return v

    @field_validator("low", "open", "close")
    @classmethod
    def validate_positive_price(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Prices must be positive")
        return v

    @field_validator("volume")
    @classmethod
    def validate_volume(cls, v: int) -> int:
        if v < 0:
            raise ValueError("Volume must be non-negative")
        return v


class FundNav(BaseModel):
    instrument_id: str
    date: str  # YYYY-MM-DD
    nav: float
    source: str
    retrieved_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("nav")
    @classmethod
    def validate_nav(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("NAV must be positive")
        return v


class MarketQuote(BaseModel):
    instrument_id: str
    symbol: str
    price: float
    prev_close: Optional[float] = None
    change: Optional[float] = None
    change_pct: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    volume: Optional[int] = None
    market_timestamp: Optional[datetime] = None
    retrieved_at: datetime = Field(default_factory=datetime.utcnow)
    source: str
    freshness: DataFreshness = DataFreshness.LAST_CLOSE
    note: Optional[str] = None


class Transaction(BaseModel):
    tx_id: str
    instrument_id: str
    transaction_type: TransactionType
    date: str  # YYYY-MM-DD
    amount: str  # Stored as Decimal string for exact financial accounting
    units: str  # Stored as Decimal string
    price_or_nav: str  # Stored as Decimal string
    charges: str = "0"
    taxes: str = "0"
    source: str = "manual"
    notes: Optional[str] = None
    reversal_of_tx_id: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)

    @property
    def amount_dec(self) -> Decimal:
        return Decimal(self.amount)

    @property
    def units_dec(self) -> Decimal:
        return Decimal(self.units)

    @property
    def price_dec(self) -> Decimal:
        return Decimal(self.price_or_nav)

    @property
    def charges_dec(self) -> Decimal:
        return Decimal(self.charges)

    @property
    def taxes_dec(self) -> Decimal:
        return Decimal(self.taxes)


class Holding(BaseModel):
    instrument_id: str
    instrument_type: InstrumentType
    symbol: str
    name: str
    total_units: str
    avg_cost: str
    total_invested: str
    realized_pnl: str = "0"
    total_dividends: str = "0"
    total_charges: str = "0"
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class SipInstalment(BaseModel):
    instalment_id: str
    scheduled_date: str
    debit_date: Optional[str] = None
    allotment_date: Optional[str] = None
    amount: str
    nav: Optional[str] = None
    units: Optional[str] = None
    status: InstalmentStatus = InstalmentStatus.SCHEDULED
    tx_id: Optional[str] = None


class SipSchedule(BaseModel):
    sip_id: str
    instrument_id: str
    scheme_name: str
    amount: str
    frequency: SipFrequency = SipFrequency.MONTHLY
    day_of_month: int = 5
    start_date: str
    end_date: Optional[str] = None
    step_up_percent: float = 0.0
    status: SipStatus = SipStatus.ACTIVE
    source: str = "manual"  # "zerodha" for SIPs imported from Kite (values come from the fund holding)
    base_amount: Optional[str] = None  # the amount YOU want as normal; the advisor tilts around this, never compounds
    completed_instalments: Optional[int] = None
    next_instalment: Optional[str] = None
    instalments: List[SipInstalment] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class WatchlistItem(BaseModel):
    instrument_id: str
    added_at: datetime = Field(default_factory=datetime.utcnow)
    notes: Optional[str] = None
    target_price: Optional[float] = None


class IndicatorSnapshot(BaseModel):
    instrument_id: str
    date: str
    sma_20: Optional[float] = None
    sma_50: Optional[float] = None
    sma_100: Optional[float] = None
    sma_200: Optional[float] = None
    ema_12: Optional[float] = None
    ema_26: Optional[float] = None
    rsi_14: Optional[float] = None
    macd: Optional[float] = None
    macd_signal: Optional[float] = None
    macd_hist: Optional[float] = None
    volatility_annual: Optional[float] = None
    max_drawdown: Optional[float] = None
    high_52w: Optional[float] = None
    low_52w: Optional[float] = None
    calculation_version: str = "1.0.0"
    calculated_at: datetime = Field(default_factory=datetime.utcnow)


class PortfolioSnapshot(BaseModel):
    date: str
    total_invested: float
    current_value: float
    unrealized_pnl: float
    realized_pnl: float
    absolute_return_pct: float
    xirr_pct: Optional[float] = None
    stocks_value: float
    funds_value: float
    calculation_version: str = "1.0.0"
    created_at: datetime = Field(default_factory=datetime.utcnow)


class AlertRule(BaseModel):
    rule_id: str
    instrument_id: str
    rule_type: AlertRuleType
    threshold: Optional[float] = None
    threshold_percent: Optional[float] = None
    frequency: AlertFrequency = AlertFrequency.DAILY_CLOSE
    repeat_mode: AlertRepeatMode = AlertRepeatMode.COOLDOWN
    cooldown_hours: int = 24
    active: bool = True
    state: AlertState = AlertState.ARMED
    last_evaluated_value: Optional[float] = None
    last_triggered_value: Optional[float] = None
    last_triggered_at: Optional[datetime] = None
    snoozed_until: Optional[datetime] = None
    chat_id: Optional[int] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class AlertEvent(BaseModel):
    event_id: str
    rule_id: str
    instrument_id: str
    rule_type: AlertRuleType
    triggered_value: float
    threshold_value: Optional[float] = None
    message: str
    triggered_at: datetime = Field(default_factory=datetime.utcnow)
    delivery_status: DeliveryStatus = DeliveryStatus.PENDING
    telegram_message_id: Optional[int] = None
    retry_count: int = 0
    error_reason: Optional[str] = None
    delivered_at: Optional[datetime] = None


class SyncMetadata(BaseModel):
    sync_key: str  # e.g., f"{instrument_id}:{provider}:{data_type}"
    instrument_id: str
    provider: str
    data_type: str
    last_synced_date: Optional[str] = None
    last_sync_at: datetime = Field(default_factory=datetime.utcnow)
    status: str = "OK"
    error_message: Optional[str] = None
    records_synced: int = 0


class BotSettings(BaseModel):
    chat_id: int
    notifications_enabled: bool = True
    daily_summary_enabled: bool = True
    daily_summary_time: str = "19:30"
    default_chart_period: str = "6M"
    sip_flex_pct: int = 50  # advisor may suggest SIP amounts within +/- this % of your base (0 turns suggestions off)
    gold_target_pct: float = 10.0  # target share of your portfolio in gold
    plan: Optional[Dict[str, float]] = None  # monthly plan: {bucket: rupees}; None until the user sets or skips it
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FundamentalRecord(BaseModel):
    instrument_id: str
    period_end: str
    pe_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    roe: Optional[float] = None
    debt_to_equity: Optional[float] = None
    market_cap: Optional[float] = None
    dividend_yield: Optional[float] = None
    source: str
    retrieved_at: datetime = Field(default_factory=datetime.utcnow)
