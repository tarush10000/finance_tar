"""Guided ConversationHandler wizards for transactions, SIPs, and alerts."""

import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from backend.app.data_sources.mfapi_provider import MfapiProvider
from backend.app.database.connection import get_database
from backend.app.database.repositories import AlertRepository, InstrumentRepository
from backend.app.models.schemas import (
    AlertFrequency,
    AlertRepeatMode,
    AlertRule,
    AlertRuleType,
    Instrument,
    InstrumentType,
    SipFrequency,
    TransactionType,
)
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist

# Transaction wizard states
TX_ASSET_TYPE, TX_INSTRUMENT, TX_TYPE, TX_UNITS, TX_PRICE, TX_DATE, TX_CHARGES, TX_CONFIRM = range(8)

# Alert wizard states
AL_INSTRUMENT, AL_CONDITION, AL_THRESHOLD, AL_FREQ, AL_REPEAT, AL_CONFIRM = range(10, 16)

# SIP wizard states
SIP_INSTRUMENT, SIP_AMOUNT, SIP_FREQ, SIP_DAY, SIP_START, SIP_CONFIRM = range(20, 26)


async def cancel_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("wizard", None)
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text("❌ Cancelled.")
    elif update.message:
        await update.message.reply_text("❌ Cancelled.")
    return ConversationHandler.END


# ---------------- /add TRANSACTION WIZARD ----------------

async def add_tx_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["wizard"] = {}
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📈 Stock", callback_data="wiz_tx_asset:stock"),
                InlineKeyboardButton("🏦 Mutual Fund", callback_data="wiz_tx_asset:mutual_fund"),
            ],
            [InlineKeyboardButton("❌ Cancel", callback_data="wiz_cancel")],
        ]
    )
    await update.message.reply_text("What do you want to add?", reply_markup=kb)
    return TX_ASSET_TYPE


async def add_tx_asset_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    asset_type = query.data.split(":")[1]
    context.user_data["wizard"]["asset_type"] = asset_type
    prompt = (
        "Enter stock symbol (e.g. `RELIANCE` or `TCS`):"
        if asset_type == "stock"
        else "Enter mutual fund scheme code or name (e.g. `119551` or `Parag Parikh`):"
    )
    await query.edit_message_text(prompt, parse_mode="Markdown")
    return TX_INSTRUMENT


async def add_tx_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    wiz: Dict[str, Any] = context.user_data["wizard"]
    db = get_database()
    inst_repo = InstrumentRepository(db)

    if wiz["asset_type"] == "stock":
        sym = text.upper().replace(".NS", "")
        inst_id = f"stock_nse_{sym.lower()}"
        inst = await inst_repo.get_by_id(inst_id)
        if not inst:
            inst = Instrument(
                _id=inst_id,
                type=InstrumentType.STOCK,
                symbol=sym,
                exchange="NSE",
                company_name=sym,
                provider_symbols={"fyers": f"NSE:{sym}-EQ"},
            )
            await inst_repo.upsert(inst)
        wiz["instrument_id"] = inst.id
        wiz["instrument_label"] = f"{inst.symbol} (NSE)"
    else:
        if text.isdigit():
            inst_id = f"mf_{text}"
            inst = await inst_repo.get_by_id(inst_id)
            if not inst:
                name = f"Scheme {text}"
                try:
                    meta = await MfapiProvider().get_scheme_meta(text)
                    name = meta.get("scheme_name") or name
                except Exception:
                    pass
                inst = Instrument(
                    _id=inst_id,
                    type=InstrumentType.MUTUAL_FUND,
                    symbol=text,
                    scheme_code=text,
                    company_name=name,
                    provider_symbols={"mfapi": text},
                )
                await inst_repo.upsert(inst)
            wiz["instrument_id"] = inst.id
            wiz["instrument_label"] = f"{inst.company_name} ({text})"
        else:
            matches = await inst_repo.find_by_symbol_or_code(text)
            if matches:
                inst = matches[0]
                wiz["instrument_id"] = inst.id
                wiz["instrument_label"] = f"{inst.company_name} ({inst.symbol})"
            else:
                try:
                    mf_matches = await MfapiProvider().get_instruments(text)
                except Exception:
                    mf_matches = []
                if not mf_matches:
                    await update.message.reply_text("No matching mutual fund found. Enter a numeric scheme code:")
                    return TX_INSTRUMENT
                top = mf_matches[0]
                code = top["scheme_code"]
                inst = Instrument(
                    _id=f"mf_{code}",
                    type=InstrumentType.MUTUAL_FUND,
                    symbol=code,
                    scheme_code=code,
                    company_name=top["scheme_name"],
                    plan=top.get("plan"),
                    option=top.get("option"),
                    provider_symbols={"mfapi": code},
                )
                await inst_repo.upsert(inst)
                wiz["instrument_id"] = inst.id
                wiz["instrument_label"] = f"{inst.company_name} ({code})"

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Buy", callback_data="wiz_tx_type:BUY"),
                InlineKeyboardButton("Sell", callback_data="wiz_tx_type:SELL"),
                InlineKeyboardButton("Dividend", callback_data="wiz_tx_type:DIVIDEND"),
            ],
            [InlineKeyboardButton("❌ Cancel", callback_data="wiz_cancel")],
        ]
    )
    await update.message.reply_text(
        f"Instrument: *{wiz['instrument_label']}*\nSelect transaction type:",
        reply_markup=kb,
        parse_mode="Markdown",
    )
    return TX_TYPE


async def add_tx_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    tx_type = query.data.split(":")[1]
    context.user_data["wizard"]["tx_type"] = tx_type
    await query.edit_message_text("Enter quantity / units (e.g. `10` or `42.5`):", parse_mode="Markdown")
    return TX_UNITS


async def add_tx_units(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        units = Decimal(update.message.text.strip())
        if units <= 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        await update.message.reply_text("Please enter a valid positive number for units:")
        return TX_UNITS
    context.user_data["wizard"]["units"] = str(units)
    await update.message.reply_text("Enter price / NAV per unit in INR (e.g. `1470.50`):", parse_mode="Markdown")
    return TX_PRICE


async def add_tx_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        price = Decimal(update.message.text.strip())
        if price <= 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        await update.message.reply_text("Please enter a valid positive number for price/NAV:")
        return TX_PRICE
    context.user_data["wizard"]["price"] = str(price)
    today_str = today_ist().isoformat()
    await update.message.reply_text(f"Enter date (`YYYY-MM-DD`) or type `today` ({today_str}):", parse_mode="Markdown")
    return TX_DATE


async def add_tx_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = update.message.text.strip().lower()
    tx_date = today_ist().isoformat() if raw == "today" else raw
    if len(tx_date) != 10 or tx_date[4] != "-" or tx_date[7] != "-":
        await update.message.reply_text("Invalid date format. Use `YYYY-MM-DD` or `today`:", parse_mode="Markdown")
        return TX_DATE
    context.user_data["wizard"]["date"] = tx_date
    await update.message.reply_text("Enter brokerage/charges in INR (or `0` to skip):", parse_mode="Markdown")
    return TX_CHARGES


async def add_tx_charges(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = update.message.text.strip()
    try:
        charges = Decimal(raw) if raw else Decimal("0")
        if charges < 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        await update.message.reply_text("Enter a valid non-negative amount for charges (or `0`):", parse_mode="Markdown")
        return TX_CHARGES

    wiz = context.user_data["wizard"]
    wiz["charges"] = str(charges)
    total = (Decimal(wiz["units"]) * Decimal(wiz["price"])) + charges
    summary = (
        f"🧾 *Review Transaction*\n"
        f"Instrument: `{wiz['instrument_label']}`\n"
        f"Type: `{wiz['tx_type']}`\n"
        f"Units: `{wiz['units']}`\n"
        f"Price/NAV: `₹{wiz['price']}`\n"
        f"Date: `{wiz['date']}`\n"
        f"Charges: `₹{wiz['charges']}`\n"
        f"Total: `₹{total:,.2f}`"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Confirm", callback_data="wiz_tx_confirm:yes"),
                InlineKeyboardButton("❌ Cancel", callback_data="wiz_cancel"),
            ]
        ]
    )
    await update.message.reply_text(summary, reply_markup=kb, parse_mode="Markdown")
    return TX_CONFIRM


async def add_tx_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    wiz = context.user_data.pop("wizard", {})
    svc = PortfolioService(get_database())
    tx, holding = await svc.record_transaction(
        instrument_id=wiz["instrument_id"],
        tx_type=TransactionType(wiz["tx_type"]),
        tx_date=wiz["date"],
        units=Decimal(wiz["units"]),
        price_or_nav=Decimal(wiz["price"]),
        charges=Decimal(wiz["charges"]),
    )
    await query.edit_message_text(
        f"✅ Recorded `{tx.tx_id}`.\nUpdated position: `{holding.total_units}` units @ avg `₹{holding.avg_cost}`.",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ---------------- /addalert ALERT WIZARD ----------------

async def add_alert_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["wizard"] = {"chat_id": update.effective_chat.id}
    await update.message.reply_text("Enter symbol or scheme code for the alert (e.g. `RELIANCE` or `119551`):", parse_mode="Markdown")
    return AL_INSTRUMENT


async def add_alert_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query_txt = update.message.text.strip()
    matches = await InstrumentRepository(get_database()).find_by_symbol_or_code(query_txt)
    if not matches:
        await update.message.reply_text("Instrument not found in registry. Add a transaction or register it first, or try another symbol:")
        return AL_INSTRUMENT
    inst = matches[0]
    context.user_data["wizard"]["instrument_id"] = inst.id
    context.user_data["wizard"]["symbol"] = inst.symbol

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Price Above", callback_data="wiz_al_cond:price_above"),
                InlineKeyboardButton("Price Below", callback_data="wiz_al_cond:price_below"),
            ],
            [
                InlineKeyboardButton("Daily Rise %", callback_data="wiz_al_cond:daily_rise"),
                InlineKeyboardButton("Daily Fall %", callback_data="wiz_al_cond:daily_fall"),
            ],
            [
                InlineKeyboardButton("Drawdown %", callback_data="wiz_al_cond:drawdown_from_peak"),
                InlineKeyboardButton("RSI Below", callback_data="wiz_al_cond:rsi_below"),
            ],
            [
                InlineKeyboardButton("New 52W High", callback_data="wiz_al_cond:new_52w_high"),
                InlineKeyboardButton("❌ Cancel", callback_data="wiz_cancel"),
            ],
        ]
    )
    await update.message.reply_text(f"Choose alert condition for *{inst.symbol}*:", reply_markup=kb, parse_mode="Markdown")
    return AL_CONDITION


async def add_alert_condition(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    cond = query.data.split(":")[1]
    context.user_data["wizard"]["rule_type"] = cond
    if cond == "new_52w_high":
        context.user_data["wizard"]["threshold"] = None
        return await _prompt_alert_freq(query)
    await query.edit_message_text("Enter threshold value (price, RSI, or % number):", parse_mode="Markdown")
    return AL_THRESHOLD


async def add_alert_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        val = float(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("Enter a valid numeric threshold:")
        return AL_THRESHOLD
    context.user_data["wizard"]["threshold"] = val
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Market Session", callback_data="wiz_al_freq:MARKET_SESSION"),
                InlineKeyboardButton("Daily Close", callback_data="wiz_al_freq:DAILY_CLOSE"),
            ]
        ]
    )
    await update.message.reply_text("Select evaluation frequency:", reply_markup=kb)
    return AL_FREQ


async def _prompt_alert_freq(query: Any) -> int:
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Market Session", callback_data="wiz_al_freq:MARKET_SESSION"),
                InlineKeyboardButton("Daily Close", callback_data="wiz_al_freq:DAILY_CLOSE"),
            ]
        ]
    )
    await query.edit_message_text("Select evaluation frequency:", reply_markup=kb)
    return AL_FREQ


async def add_alert_freq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["wizard"]["frequency"] = query.data.split(":")[1]
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Once", callback_data="wiz_al_rep:ONCE"),
                InlineKeyboardButton("Cooldown (24h)", callback_data="wiz_al_rep:COOLDOWN"),
            ]
        ]
    )
    await query.edit_message_text("Select repeat mode:", reply_markup=kb)
    return AL_REPEAT


async def add_alert_repeat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rep = query.data.split(":")[1]
    wiz = context.user_data.pop("wizard", {})
    rt = AlertRuleType(wiz["rule_type"])
    val = wiz.get("threshold")
    is_pct = rt in (AlertRuleType.DAILY_RISE, AlertRuleType.DAILY_FALL, AlertRuleType.DRAWDOWN_FROM_PEAK)

    rule = AlertRule(
        rule_id=f"rule_{uuid.uuid4().hex[:10]}",
        instrument_id=wiz["instrument_id"],
        rule_type=rt,
        threshold=None if is_pct else val,
        threshold_percent=val if is_pct else None,
        frequency=AlertFrequency(wiz["frequency"]),
        repeat_mode=AlertRepeatMode(rep),
        chat_id=wiz["chat_id"],
    )
    await AlertRepository(get_database()).upsert_rule(rule)
    await query.edit_message_text(f"✅ Alert rule `{rule.rule_id}` created for *{wiz['symbol']}*.", parse_mode="Markdown")
    return ConversationHandler.END


# ---------------- /addsip SIP WIZARD ----------------

async def add_sip_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["wizard"] = {}
    await update.message.reply_text("Enter mutual fund scheme code (e.g. `119551`):", parse_mode="Markdown")
    return SIP_INSTRUMENT


async def add_sip_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = update.message.text.strip()
    inst_repo = InstrumentRepository(get_database())
    inst_id = f"mf_{code}"
    inst = await inst_repo.get_by_id(inst_id)
    if not inst:
        inst = Instrument(
            _id=inst_id,
            type=InstrumentType.MUTUAL_FUND,
            symbol=code,
            scheme_code=code,
            company_name=f"Scheme {code}",
            provider_symbols={"mfapi": code},
        )
        await inst_repo.upsert(inst)
    context.user_data["wizard"]["instrument_id"] = inst.id
    await update.message.reply_text("Enter SIP instalment amount in INR (e.g. `5000`):", parse_mode="Markdown")
    return SIP_AMOUNT


async def add_sip_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        amt = Decimal(update.message.text.strip())
        if amt <= 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        await update.message.reply_text("Enter a valid positive amount:")
        return SIP_AMOUNT
    context.user_data["wizard"]["amount"] = str(amt)
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Monthly", callback_data="wiz_sip_freq:MONTHLY"),
                InlineKeyboardButton("Weekly", callback_data="wiz_sip_freq:WEEKLY"),
                InlineKeyboardButton("Quarterly", callback_data="wiz_sip_freq:QUARTERLY"),
            ]
        ]
    )
    await update.message.reply_text("Select SIP frequency:", reply_markup=kb)
    return SIP_FREQ


async def add_sip_freq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["wizard"]["frequency"] = query.data.split(":")[1]
    await query.edit_message_text("Enter scheduled day of month (1-28, e.g. `5`):", parse_mode="Markdown")
    return SIP_DAY


async def add_sip_day(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        day = int(update.message.text.strip())
        if not (1 <= day <= 28):
            raise ValueError()
    except ValueError:
        await update.message.reply_text("Enter a day between 1 and 28:")
        return SIP_DAY
    wiz = context.user_data.pop("wizard", {})
    sip = await PortfolioService(get_database()).create_sip(
        instrument_id=wiz["instrument_id"],
        amount=Decimal(wiz["amount"]),
        frequency=SipFrequency(wiz["frequency"]),
        day_of_month=day,
        start_date=today_ist().isoformat(),
    )
    await update.message.reply_text(f"✅ SIP `{sip.sip_id}` created (₹{sip.amount} {sip.frequency.value}).", parse_mode="Markdown")
    return ConversationHandler.END


def build_wizard_handlers() -> list[ConversationHandler]:
    tx_conv = ConversationHandler(
        entry_points=[CommandHandler("add", add_tx_start)],
        states={
            TX_ASSET_TYPE: [CallbackQueryHandler(add_tx_asset_type, pattern="^wiz_tx_asset:")],
            TX_INSTRUMENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_tx_instrument)],
            TX_TYPE: [CallbackQueryHandler(add_tx_type, pattern="^wiz_tx_type:")],
            TX_UNITS: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_tx_units)],
            TX_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_tx_price)],
            TX_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_tx_date)],
            TX_CHARGES: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_tx_charges)],
            TX_CONFIRM: [CallbackQueryHandler(add_tx_confirm, pattern="^wiz_tx_confirm:")],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_wizard),
            CallbackQueryHandler(cancel_wizard, pattern="^wiz_cancel$"),
        ],
    )
    alert_conv = ConversationHandler(
        entry_points=[CommandHandler("addalert", add_alert_start)],
        states={
            AL_INSTRUMENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_alert_instrument)],
            AL_CONDITION: [CallbackQueryHandler(add_alert_condition, pattern="^wiz_al_cond:")],
            AL_THRESHOLD: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_alert_threshold)],
            AL_FREQ: [CallbackQueryHandler(add_alert_freq, pattern="^wiz_al_freq:")],
            AL_REPEAT: [CallbackQueryHandler(add_alert_repeat, pattern="^wiz_al_rep:")],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_wizard),
            CallbackQueryHandler(cancel_wizard, pattern="^wiz_cancel$"),
        ],
    )
    sip_conv = ConversationHandler(
        entry_points=[CommandHandler("addsip", add_sip_start)],
        states={
            SIP_INSTRUMENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_sip_instrument)],
            SIP_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_sip_amount)],
            SIP_FREQ: [CallbackQueryHandler(add_sip_freq, pattern="^wiz_sip_freq:")],
            SIP_DAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_sip_day)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_wizard),
            CallbackQueryHandler(cancel_wizard, pattern="^wiz_cancel$"),
        ],
    )
    return [tx_conv, alert_conv, sip_conv]
