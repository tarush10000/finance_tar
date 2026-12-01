"""Guided ConversationHandler wizards for transactions (/add), SIPs (/addsip) and alerts (/addalert)."""

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from backend.app.analysis.plan import BUCKETS, DEFAULT_PLAN, clean_plan, parse_amount, plan_total
from backend.app.config import get_settings
from backend.app.database.connection import get_database
from backend.app.database.repositories import AlertRepository, BotStateRepository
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
from backend.app.services.instrument_resolver import InstrumentResolver
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist
from telegram_bot.utils import backfill_history, esc

# Transaction wizard states
TX_ASSET_TYPE, TX_INSTRUMENT, TX_TYPE, TX_UNITS, TX_PRICE, TX_DATE, TX_CHARGES, TX_CONFIRM = range(8)

# Alert wizard states
AL_INSTRUMENT, AL_CONDITION, AL_THRESHOLD, AL_FREQ, AL_REPEAT = range(10, 15)

# SIP wizard states
SIP_INSTRUMENT, SIP_AMOUNT, SIP_FREQ, SIP_DAY, SIP_CONFIRM = range(20, 25)

# Monthly plan wizard state
(PLAN_AMOUNT,) = range(30, 31)

CANCEL_ROW = [InlineKeyboardButton("❌ Cancel", callback_data="wiz_cancel")]

# rule_type -> (button label, needs threshold?, threshold is a percentage?, prompt)
ALERT_CONDITIONS = {
    "price_above": ("Price Above", True, False, "Enter the price (₹) to alert above:"),
    "price_below": ("Price Below", True, False, "Enter the price (₹) to alert below:"),
    "daily_rise": ("Daily Rise %", True, True, "Enter the daily rise % (e.g. `3`):"),
    "daily_fall": ("Daily Fall %", True, True, "Enter the daily fall % (e.g. `3`):"),
    "drawdown_from_peak": ("Drawdown %", True, True, "Enter drawdown % from 52-week peak (e.g. `10`):"),
    "rsi_below": ("RSI Below", True, False, "Enter the RSI(14) level (e.g. `30`):"),
    "rsi_above": ("RSI Above", True, False, "Enter the RSI(14) level (e.g. `70`):"),
    "new_52w_high": ("New 52W High", False, False, ""),
    "new_52w_low": ("New 52W Low", False, False, ""),
    "ma_crossover": ("SMA20 > SMA50", False, False, ""),
    "nav_movement": ("NAV Move %", True, True, "Enter NAV movement % (e.g. `1.5`):"),
}
FUND_CONDITIONS = ["nav_movement", "drawdown_from_peak", "rsi_below", "rsi_above", "new_52w_high"]
STOCK_CONDITIONS = [k for k in ALERT_CONDITIONS if k != "nav_movement"]


async def _reply(update: Update, text: str, **kwargs: Any) -> None:
    """Edit the originating message for button presses, otherwise send a new message."""
    if update.callback_query:
        await update.callback_query.edit_message_text(text, **kwargs)
    else:
        await update.effective_message.reply_text(text, **kwargs)


def _wiz(context: ContextTypes.DEFAULT_TYPE) -> Dict[str, Any]:
    return context.user_data.setdefault("wizard", {})


async def _authorized(update: Update) -> bool:
    allowed = get_settings().allowed_chat_id_list
    chat = update.effective_chat
    if allowed and not (chat and chat.id in allowed):
        await _reply(update, "⛔ Unauthorized chat ID.")
        return False
    return True


async def cancel_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("wizard", None)
    if update.callback_query:
        await update.callback_query.answer()
    await _reply(update, "❌ Cancelled.")
    return ConversationHandler.END


async def _stale_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """A button from an old/expired wizard message was pressed."""
    await update.callback_query.answer("This step has expired. Please start again.", show_alert=True)
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Shared instrument picker (stock ticker/name search or mutual fund code/name search)
# ---------------------------------------------------------------------------

async def _find_instrument(update: Update, kind: str, text: str) -> Optional[Instrument]:
    """Resolve text to an instrument, or show a pick-list of search results and return None."""
    resolver = InstrumentResolver(get_database())
    text = text.strip()
    if kind == "stock":
        if " " not in text:
            inst = await resolver.ensure_stock(text)
            if inst:
                return inst
        results = await resolver.search_stocks(text)
        if not results:
            await _reply(
                update,
                f"No NSE/BSE stock found for `{esc(text)}`. Try the ticker (e.g. `RELIANCE`) or another name:",
                parse_mode="Markdown",
            )
            return None
        rows = [
            [InlineKeyboardButton(f"{r['symbol']} — {r['name'][:30]}", callback_data=f"wiz_pick:stock:{r['symbol']}")]
            for r in results[:6]
        ]
    else:
        if text.isdigit():
            inst = await resolver.ensure_fund(text)
            if inst:
                return inst
            await _reply(update, f"Scheme code `{text}` not found. Enter a valid code or a fund name:", parse_mode="Markdown")
            return None
        results = await resolver.search_funds(text)
        if not results:
            await _reply(update, "No matching mutual fund found. Try another name or a numeric scheme code:")
            return None
        rows = [
            [InlineKeyboardButton(r["scheme_name"][:55], callback_data=f"wiz_pick:mf:{r['scheme_code']}")]
            for r in results[:8]
        ]
    rows.append(CANCEL_ROW)
    await _reply(update, "Select the instrument (or type another search):", reply_markup=InlineKeyboardMarkup(rows))
    return None


async def _pick_instrument(update: Update) -> Optional[Instrument]:
    """Resolve a `wiz_pick:<kind>:<id>` button press."""
    query = update.callback_query
    await query.answer()
    _, kind, ident = query.data.split(":", 2)
    resolver = InstrumentResolver(get_database())
    inst = await (resolver.ensure_stock(ident) if kind == "stock" else resolver.ensure_fund(ident))
    if not inst:
        await _reply(update, "Could not load that instrument. Please search again:")
    return inst


# ---------------------------------------------------------------------------
# /add  — transaction wizard
# ---------------------------------------------------------------------------

async def add_tx_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await _authorized(update):
        return ConversationHandler.END
    if update.callback_query:
        await update.callback_query.answer()
    context.user_data["wizard"] = {}
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📈 Stock / ETF", callback_data="wiz_tx_asset:stock"),
                InlineKeyboardButton("🏦 Mutual Fund", callback_data="wiz_tx_asset:mutual_fund"),
            ],
            CANCEL_ROW,
        ]
    )
    await update.effective_message.reply_text(
        "➕ *Record an investment you made*\n"
        "I'll ask a few simple questions (about 1 minute). Nothing is saved until you confirm.\n"
        "_You can send /cancel at any time._\n\n"
        "What did you buy?",
        reply_markup=kb,
        parse_mode="Markdown",
    )
    return TX_ASSET_TYPE


async def add_tx_asset_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    asset_type = query.data.split(":")[1]
    _wiz(context)["asset_type"] = "stock" if asset_type == "stock" else "mf"
    prompt = (
        "Type the company name or ticker (e.g. `RELIANCE`, `TCS`, `tata motors`). ETFs like `NIFTYBEES` work too:"
        if asset_type == "stock"
        else "Type the fund name (e.g. `parag parikh flexi`) or its scheme code. Pick the *Direct – Growth* version if unsure:"
    )
    await query.edit_message_text(prompt, parse_mode="Markdown")
    return TX_INSTRUMENT


async def _tx_instrument_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE, inst: Instrument) -> int:
    wiz = _wiz(context)
    wiz["instrument_id"] = inst.id
    wiz["instrument_label"] = (
        f"{inst.symbol} ({inst.exchange})" if inst.type == InstrumentType.STOCK else f"{inst.company_name} ({inst.symbol})"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Buy", callback_data="wiz_tx_type:BUY"),
                InlineKeyboardButton("Sell", callback_data="wiz_tx_type:SELL"),
                InlineKeyboardButton("Dividend", callback_data="wiz_tx_type:DIVIDEND"),
            ],
            CANCEL_ROW,
        ]
    )
    await _reply(
        update,
        f"Instrument: *{esc(wiz['instrument_label'])}*\nSelect transaction type:",
        reply_markup=kb,
        parse_mode="Markdown",
    )
    return TX_TYPE


async def add_tx_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    inst = await _find_instrument(update, _wiz(context).get("asset_type", "stock"), update.message.text)
    if inst is None:
        return TX_INSTRUMENT
    return await _tx_instrument_chosen(update, context, inst)


async def add_tx_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    inst = await _pick_instrument(update)
    if inst is None:
        return TX_INSTRUMENT
    return await _tx_instrument_chosen(update, context, inst)


async def add_tx_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    tx_type = query.data.split(":")[1]
    _wiz(context)["tx_type"] = tx_type
    if tx_type == "DIVIDEND":
        text = "Enter the number of units/shares that received the dividend:"
    else:
        text = "Enter quantity / units (e.g. `10` or `42.5`):"
    await query.edit_message_text(text, parse_mode="Markdown")
    return TX_UNITS


def _positive_decimal(raw: str) -> Optional[Decimal]:
    try:
        val = Decimal(raw.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return val if val.is_finite() and val > 0 else None


async def add_tx_units(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    units = _positive_decimal(update.message.text)
    if units is None:
        await update.message.reply_text("Please enter a number greater than 0 (e.g. 10 or 42.5):")
        return TX_UNITS
    wiz = _wiz(context)
    wiz["units"] = str(units)
    rows = []
    # offer today's market price as a one-tap answer
    inst = await InstrumentResolver(get_database()).repo.get_by_id(wiz.get("instrument_id", ""))
    if inst and wiz.get("tx_type") != "DIVIDEND":
        try:
            from backend.app.ingestion.data_service import MarketDataService

            q = await MarketDataService(get_database()).get_latest_quote(inst)
            if q.price > 0:
                wiz["latest_price"] = str(round(q.price, 4))
                rows.append([InlineKeyboardButton(f"Use today's price ₹{q.price:,.2f}", callback_data="wiz_tx_price:latest")])
        except Exception:
            pass
    if wiz.get("tx_type") == "DIVIDEND":
        what = "How much dividend did you get *per share/unit*, in ₹?"
    elif wiz.get("asset_type") == "mf":
        what = "At what *NAV* (price per unit) did you buy, in ₹? You'll find it in your fund statement or app."
    else:
        what = "At what *price per share* did you buy, in ₹?"
    await update.message.reply_text(
        what, reply_markup=InlineKeyboardMarkup(rows) if rows else None, parse_mode="Markdown"
    )
    return TX_PRICE


async def _ask_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"Today ({today_ist().strftime('%d %b')})", callback_data="wiz_tx_date:today")]])
    await _reply(update, "On which date? Tap *Today* or type it as `YYYY-MM-DD` (e.g. `2026-01-15`).", reply_markup=kb, parse_mode="Markdown")
    return TX_DATE


async def add_tx_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    price = _positive_decimal(update.message.text)
    if price is None:
        await update.message.reply_text("Please enter a number greater than 0 (e.g. 1470.50):")
        return TX_PRICE
    _wiz(context)["price"] = str(price)
    return await _ask_date(update, context)


async def add_tx_price_latest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    _wiz(context)["price"] = _wiz(context).get("latest_price", "0")
    return await _ask_date(update, context)


def _parse_date(raw: str) -> Optional[str]:
    raw = raw.strip().lower()
    if raw == "today":
        return today_ist().isoformat()
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        return None
    return d.isoformat() if d <= today_ist() else None


async def _ask_charges(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("No charges / Skip", callback_data="wiz_tx_charges:skip")]])
    await _reply(update, "Any brokerage or other charges in ₹? (Tap Skip if none or you don't know.)", reply_markup=kb)
    return TX_CHARGES


async def add_tx_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    tx_date = _parse_date(update.message.text)
    if tx_date is None:
        await update.message.reply_text(
            "That date doesn't look right. Use `YYYY-MM-DD` (e.g. `2026-01-15`) and not a future date:", parse_mode="Markdown"
        )
        return TX_DATE
    _wiz(context)["date"] = tx_date
    return await _ask_charges(update, context)


async def add_tx_date_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    _wiz(context)["date"] = today_ist().isoformat()
    return await _ask_charges(update, context)


async def _tx_show_review(update: Update, context: ContextTypes.DEFAULT_TYPE, charges: Decimal) -> int:
    wiz = _wiz(context)
    wiz["charges"] = str(charges)
    total = (Decimal(wiz["units"]) * Decimal(wiz["price"])) + charges
    summary = (
        f"🧾 *Please check before saving*\n"
        f"Instrument: `{wiz['instrument_label']}`\n"
        f"Type: `{wiz['tx_type']}`\n"
        f"Units: `{wiz['units']}`\n"
        f"Price/NAV: `₹{wiz['price']}`\n"
        f"Date: `{wiz['date']}`\n"
        f"Charges: `₹{wiz['charges']}`\n"
        f"Total: `₹{total:,.2f}`"
    )
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Confirm", callback_data="wiz_tx_confirm:yes"), CANCEL_ROW[0]]]
    )
    await _reply(update, summary, reply_markup=kb, parse_mode="Markdown")
    return TX_CONFIRM


async def add_tx_charges(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = update.message.text.strip().replace(",", "")
    try:
        charges = Decimal(raw or "0")
        if charges < 0 or not charges.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        await update.message.reply_text("Enter a valid non-negative amount for charges (or `0`):", parse_mode="Markdown")
        return TX_CHARGES
    return await _tx_show_review(update, context, charges)


async def add_tx_charges_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    return await _tx_show_review(update, context, Decimal("0"))


async def add_tx_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    wiz = context.user_data.pop("wizard", {})
    if not wiz.get("instrument_id"):
        await query.edit_message_text("Session expired. Please run /add again.")
        return ConversationHandler.END
    db = get_database()
    try:
        tx, holding = await PortfolioService(db).record_transaction(
            instrument_id=wiz["instrument_id"],
            tx_type=TransactionType(wiz["tx_type"]),
            tx_date=wiz["date"],
            units=Decimal(wiz["units"]),
            price_or_nav=Decimal(wiz["price"]),
            charges=Decimal(wiz["charges"]),
        )
    except ValueError as exc:
        await query.edit_message_text(f"❌ Could not record transaction: {exc}")
        return ConversationHandler.END
    inst = await InstrumentResolver(db).repo.get_by_id(wiz["instrument_id"])
    if inst:
        await backfill_history(db, inst)
    await query.edit_message_text(
        f"✅ Recorded `{tx.tx_id}`.\nUpdated position: `{holding.total_units}` units @ avg `₹{holding.avg_cost}`.",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# /addalert — alert wizard
# ---------------------------------------------------------------------------

async def add_alert_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await _authorized(update):
        return ConversationHandler.END
    if update.callback_query:
        await update.callback_query.answer()
    context.user_data["wizard"] = {"chat_id": update.effective_chat.id}
    await update.effective_message.reply_text(
        "⏰ *Set a price alert*\nI'll message you when something happens, so you don't have to keep checking.\n\n"
        "Which stock or fund? Type its name or ticker (e.g. `RELIANCE`, `tata motors`, or a fund name).",
        parse_mode="Markdown",
    )
    return AL_INSTRUMENT


async def _alert_instrument_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE, inst: Instrument) -> int:
    wiz = _wiz(context)
    wiz["instrument_id"] = inst.id
    wiz["symbol"] = inst.symbol
    keys = FUND_CONDITIONS if inst.type == InstrumentType.MUTUAL_FUND else STOCK_CONDITIONS
    buttons = [InlineKeyboardButton(ALERT_CONDITIONS[k][0], callback_data=f"wiz_al_cond:{k}") for k in keys]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)] + [CANCEL_ROW]
    await _reply(
        update,
        f"Choose alert condition for *{esc(inst.symbol)}*:",
        reply_markup=InlineKeyboardMarkup(rows),
        parse_mode="Markdown",
    )
    return AL_CONDITION


async def add_alert_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    kind = "mf" if text.isdigit() else "stock"
    _wiz(context)["asset_type"] = kind
    inst = await _find_instrument(update, kind, text)
    if inst is None:
        return AL_INSTRUMENT
    return await _alert_instrument_chosen(update, context, inst)


async def add_alert_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    inst = await _pick_instrument(update)
    if inst is None:
        return AL_INSTRUMENT
    return await _alert_instrument_chosen(update, context, inst)


async def _prompt_alert_freq(update: Update) -> int:
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Market Session", callback_data="wiz_al_freq:MARKET_SESSION"),
                InlineKeyboardButton("Daily Close", callback_data="wiz_al_freq:DAILY_CLOSE"),
            ],
            CANCEL_ROW,
        ]
    )
    await _reply(update, "Select evaluation frequency:", reply_markup=kb)
    return AL_FREQ


async def add_alert_condition(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    cond = query.data.split(":")[1]
    if cond not in ALERT_CONDITIONS:
        return AL_CONDITION
    _wiz(context)["rule_type"] = cond
    _, needs_threshold, _, prompt = ALERT_CONDITIONS[cond]
    if not needs_threshold:
        _wiz(context)["threshold"] = None
        return await _prompt_alert_freq(update)
    await query.edit_message_text(prompt, parse_mode="Markdown")
    return AL_THRESHOLD


async def add_alert_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    val = _positive_decimal(update.message.text)
    if val is None:
        await update.message.reply_text("Enter a valid positive number:")
        return AL_THRESHOLD
    _wiz(context)["threshold"] = float(val)
    return await _prompt_alert_freq(update)


async def add_alert_freq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    _wiz(context)["frequency"] = query.data.split(":")[1]
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Once", callback_data="wiz_al_rep:ONCE"),
                InlineKeyboardButton("Cooldown (24h)", callback_data="wiz_al_rep:COOLDOWN"),
            ],
            CANCEL_ROW,
        ]
    )
    await query.edit_message_text("Select repeat mode:", reply_markup=kb)
    return AL_REPEAT


async def add_alert_repeat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rep = query.data.split(":")[1]
    wiz = context.user_data.pop("wizard", {})
    if not wiz.get("instrument_id"):
        await query.edit_message_text("Session expired. Please run /addalert again.")
        return ConversationHandler.END
    rt = AlertRuleType(wiz["rule_type"])
    val = wiz.get("threshold")
    is_pct = ALERT_CONDITIONS[wiz["rule_type"]][2]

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
    db = get_database()
    await AlertRepository(db).upsert_rule(rule)
    inst = await InstrumentResolver(db).repo.get_by_id(wiz["instrument_id"])
    if inst:
        await backfill_history(db, inst)  # indicator-based rules need price history
    await query.edit_message_text(
        f"✅ Alert rule `{rule.rule_id}` created for *{esc(wiz['symbol'])}* "
        f"(`{rt.value}`{f' {val}' if val is not None else ''}).",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# /addsip — SIP wizard
# ---------------------------------------------------------------------------

async def add_sip_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await _authorized(update):
        return ConversationHandler.END
    if update.callback_query:
        await update.callback_query.answer()
    context.user_data["wizard"] = {"asset_type": "mf"}
    await update.effective_message.reply_text(
        "🔄 *Record a SIP* (a fixed amount invested in a fund regularly)\n\n"
        "Which mutual fund? Type its name (e.g. `parag parikh flexi`) or scheme code.",
        parse_mode="Markdown",
    )
    return SIP_INSTRUMENT


async def _sip_instrument_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE, inst: Instrument) -> int:
    _wiz(context)["instrument_id"] = inst.id
    _wiz(context)["instrument_label"] = inst.company_name
    await _reply(
        update,
        f"Fund: *{esc(inst.company_name)}*\nEnter SIP instalment amount in INR (e.g. `5000`):",
        parse_mode="Markdown",
    )
    return SIP_AMOUNT


async def add_sip_instrument(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    inst = await _find_instrument(update, "mf", update.message.text)
    if inst is None:
        return SIP_INSTRUMENT
    return await _sip_instrument_chosen(update, context, inst)


async def add_sip_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    inst = await _pick_instrument(update)
    if inst is None:
        return SIP_INSTRUMENT
    return await _sip_instrument_chosen(update, context, inst)


async def add_sip_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    amt = _positive_decimal(update.message.text)
    if amt is None:
        await update.message.reply_text("Enter a valid positive amount:")
        return SIP_AMOUNT
    _wiz(context)["amount"] = str(amt)
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Monthly", callback_data="wiz_sip_freq:MONTHLY"),
                InlineKeyboardButton("Weekly", callback_data="wiz_sip_freq:WEEKLY"),
                InlineKeyboardButton("Quarterly", callback_data="wiz_sip_freq:QUARTERLY"),
            ],
            CANCEL_ROW,
        ]
    )
    await update.message.reply_text("Select SIP frequency:", reply_markup=kb)
    return SIP_FREQ


async def _sip_show_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    wiz = _wiz(context)
    day_line = "" if wiz["frequency"] == "WEEKLY" else f"Day of month: `{wiz['day']}`\n"
    text = (
        f"🧾 *Review SIP*\n"
        f"Fund: `{wiz['instrument_label'][:60]}`\n"
        f"Amount: `₹{Decimal(wiz['amount']):,.2f}`\n"
        f"Frequency: `{wiz['frequency']}`\n"
        f"{day_line}"
        f"Start: `{today_ist().isoformat()}`"
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Confirm", callback_data="wiz_sip_confirm:yes"), CANCEL_ROW[0]]])
    await _reply(update, text, reply_markup=kb, parse_mode="Markdown")
    return SIP_CONFIRM


async def add_sip_freq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    freq = query.data.split(":")[1]
    _wiz(context)["frequency"] = freq
    if freq == "WEEKLY":
        _wiz(context)["day"] = today_ist().weekday() + 1
        return await _sip_show_review(update, context)
    await query.edit_message_text("Enter scheduled day of month (1-28, e.g. `5`):", parse_mode="Markdown")
    return SIP_DAY


async def add_sip_day(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        day = int(update.message.text.strip())
        if not (1 <= day <= 28):
            raise ValueError
    except ValueError:
        await update.message.reply_text("Enter a day between 1 and 28:")
        return SIP_DAY
    _wiz(context)["day"] = day
    return await _sip_show_review(update, context)


async def add_sip_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    wiz = context.user_data.pop("wizard", {})
    if not wiz.get("instrument_id"):
        await query.edit_message_text("Session expired. Please run /addsip again.")
        return ConversationHandler.END
    db = get_database()
    sip = await PortfolioService(db).create_sip(
        instrument_id=wiz["instrument_id"],
        amount=Decimal(wiz["amount"]),
        frequency=SipFrequency(wiz["frequency"]),
        day_of_month=int(wiz["day"]),
        start_date=today_ist().isoformat(),
    )
    inst = await InstrumentResolver(db).repo.get_by_id(wiz["instrument_id"])
    if inst:
        await backfill_history(db, inst)
    await query.edit_message_text(
        f"✅ SIP `{sip.sip_id}` created: ₹{Decimal(sip.amount):,.0f} {sip.frequency.value} in *{esc(sip.scheme_name)}*.\n"
        f"Use /sips to view it and record instalments.",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# /plan  — monthly plan wizard (enter every amount, or edit just one)
# ---------------------------------------------------------------------------

async def _current_plan(chat_id: int) -> Dict[str, float]:
    s = await BotStateRepository(get_database()).get_or_create(chat_id)
    return clean_plan(s.plan or DEFAULT_PLAN)


async def _plan_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    wiz = _wiz(context)
    key = wiz["queue"][0]
    current = wiz["current"][key]
    step = f"{len(BUCKETS) - len(wiz['queue']) + 1} of {len(BUCKETS)} · " if wiz["mode"] == "all" else ""
    intro = ("📋 *Your monthly plan*" + chr(10) + "How much do you want to invest each month in each part? "
             "Send an amount like `10500` or `10k` (`0` for none). Tap Keep to leave the amount as shown." + chr(10) * 2
             if wiz["mode"] == "all" and len(wiz["queue"]) == len(BUCKETS) else "")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Keep ₹{current:,.0f}", callback_data="wiz_plan:keep")], CANCEL_ROW])
    await _reply(update, f"{intro}*{step}{BUCKETS[key]}*: how much per month? (now ₹{current:,.0f})",
                 reply_markup=kb, parse_mode="Markdown")
    return PLAN_AMOUNT


async def plan_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await _authorized(update):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    action = query.data.split(":", 1)[1]  # "enter" or "edit:<bucket>"
    current = await _current_plan(update.effective_chat.id)
    if action == "enter":
        context.user_data["wizard"] = {"mode": "all", "queue": list(BUCKETS), "current": current, "values": dict(current)}
    else:
        key = action.split(":", 1)[1]
        if key not in BUCKETS:
            await _reply(update, "That part of the plan doesn't exist. Open /plan again.")
            return ConversationHandler.END
        context.user_data["wizard"] = {"mode": "one", "queue": [key], "current": current, "values": dict(current)}
    return await _plan_ask(update, context)


async def _plan_record(update: Update, context: ContextTypes.DEFAULT_TYPE, amount: float) -> int:
    wiz = _wiz(context)
    if not wiz.get("queue"):
        await _reply(update, "That plan session expired. Open /plan to start again.")
        return ConversationHandler.END
    wiz["values"][wiz["queue"].pop(0)] = amount
    if wiz["queue"]:
        return await _plan_ask(update, context)

    from telegram_bot.handlers.advisor import plan_menu_view, save_plan

    plan = await save_plan(update.effective_chat.id, wiz["values"])
    context.user_data.pop("wizard", None)
    if plan_total(plan) <= 0:
        note = "⚠️ Saved, but every amount is 0. Edit at least one so I have something to work with."
    else:
        note = "✅ Plan saved."
    text, kb = plan_menu_view(plan, note)
    await _reply(update, text, reply_markup=kb, parse_mode="Markdown")
    return ConversationHandler.END


async def plan_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    amount = parse_amount(update.message.text or "")
    if amount is None:
        await update.message.reply_text("I need a rupee amount like `10500`, `10k` or `0`. Try again:", parse_mode="Markdown")
        return PLAN_AMOUNT
    return await _plan_record(update, context, float(amount))


async def plan_keep(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    wiz = _wiz(context)
    if not wiz.get("queue"):
        await _reply(update, "That plan session expired. Open /plan to start again.")
        return ConversationHandler.END
    return await _plan_record(update, context, float(wiz["current"][wiz["queue"][0]]))


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def _text() -> Any:
    return filters.TEXT & ~filters.COMMAND


def build_wizard_handlers(persistent: bool = False) -> list[ConversationHandler]:
    """Build the wizards. `persistent=True` requires an Application with persistence (webhook mode)."""
    fallbacks = [
        CommandHandler("cancel", cancel_wizard),
        CallbackQueryHandler(cancel_wizard, pattern="^wiz_cancel$"),
        CallbackQueryHandler(_stale_callback, pattern="^wiz_"),
    ]
    common: Dict[str, Any] = dict(fallbacks=fallbacks, allow_reentry=True, persistent=persistent)

    tx_conv = ConversationHandler(
        entry_points=[CommandHandler("add", add_tx_start), CallbackQueryHandler(add_tx_start, pattern="^menu:add$")],
        states={
            TX_ASSET_TYPE: [CallbackQueryHandler(add_tx_asset_type, pattern="^wiz_tx_asset:")],
            TX_INSTRUMENT: [
                CallbackQueryHandler(add_tx_pick, pattern="^wiz_pick:"),
                MessageHandler(_text(), add_tx_instrument),
            ],
            TX_TYPE: [CallbackQueryHandler(add_tx_type, pattern="^wiz_tx_type:")],
            TX_UNITS: [MessageHandler(_text(), add_tx_units)],
            TX_PRICE: [
                CallbackQueryHandler(add_tx_price_latest, pattern="^wiz_tx_price:latest$"),
                MessageHandler(_text(), add_tx_price),
            ],
            TX_DATE: [
                CallbackQueryHandler(add_tx_date_today, pattern="^wiz_tx_date:today$"),
                MessageHandler(_text(), add_tx_date),
            ],
            TX_CHARGES: [
                CallbackQueryHandler(add_tx_charges_skip, pattern="^wiz_tx_charges:skip$"),
                MessageHandler(_text(), add_tx_charges),
            ],
            TX_CONFIRM: [CallbackQueryHandler(add_tx_confirm, pattern="^wiz_tx_confirm:")],
        },
        name="tx_wizard",
        **common,
    )
    alert_conv = ConversationHandler(
        entry_points=[CommandHandler("addalert", add_alert_start), CallbackQueryHandler(add_alert_start, pattern="^menu:addalert$")],
        states={
            AL_INSTRUMENT: [
                CallbackQueryHandler(add_alert_pick, pattern="^wiz_pick:"),
                MessageHandler(_text(), add_alert_instrument),
            ],
            AL_CONDITION: [CallbackQueryHandler(add_alert_condition, pattern="^wiz_al_cond:")],
            AL_THRESHOLD: [MessageHandler(_text(), add_alert_threshold)],
            AL_FREQ: [CallbackQueryHandler(add_alert_freq, pattern="^wiz_al_freq:")],
            AL_REPEAT: [CallbackQueryHandler(add_alert_repeat, pattern="^wiz_al_rep:")],
        },
        name="alert_wizard",
        **common,
    )
    sip_conv = ConversationHandler(
        entry_points=[CommandHandler("addsip", add_sip_start), CallbackQueryHandler(add_sip_start, pattern="^menu:addsip$")],
        states={
            SIP_INSTRUMENT: [
                CallbackQueryHandler(add_sip_pick, pattern="^wiz_pick:"),
                MessageHandler(_text(), add_sip_instrument),
            ],
            SIP_AMOUNT: [MessageHandler(_text(), add_sip_amount)],
            SIP_FREQ: [CallbackQueryHandler(add_sip_freq, pattern="^wiz_sip_freq:")],
            SIP_DAY: [MessageHandler(_text(), add_sip_day)],
            SIP_CONFIRM: [CallbackQueryHandler(add_sip_confirm, pattern="^wiz_sip_confirm:")],
        },
        name="sip_wizard",
        **common,
    )
    plan_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(plan_start, pattern=r"^plan:(enter|edit:[a-z]+)$")],
        states={
            PLAN_AMOUNT: [
                CallbackQueryHandler(plan_keep, pattern="^wiz_plan:keep$"),
                MessageHandler(_text(), plan_amount),
            ],
        },
        name="plan_wizard",
        **common,
    )
    return [tx_conv, alert_conv, sip_conv, plan_conv]
