"""Telegram slash commands and inline callback handlers."""

import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from backend.app.alerts.engine import AlertEngine
from backend.app.calculations.indicators import compute_indicator_snapshot
from backend.app.config import get_settings
from backend.app.database.connection import get_database
from backend.app.database.repositories import (
    AlertRepository,
    BotStateRepository,
    InstrumentRepository,
    SnapshotRepository,
    TransactionRepository,
    WatchlistRepository,
)
from backend.app.ingestion.data_service import MarketDataService
from backend.app.models.schemas import (
    AlertState,
    Instrument,
    InstrumentType,
    SipStatus,
    TransactionType,
    WatchlistItem,
)
from backend.app.services.instrument_resolver import InstrumentResolver
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist
from telegram_bot.charts.generator import (
    chart_caption,
    render_allocation_chart,
    render_comparison_chart,
    render_drawdown_chart,
    render_nav_chart,
    render_portfolio_history_chart,
    render_price_chart,
    render_technical_chart,
)
from telegram_bot.utils import esc
from telegram_bot.keyboards.menus import (
    asset_detail_keyboard,
    home_menu_keyboard,
    more_menu_keyboard,
    paginated_instruments_keyboard,
    portfolio_keyboard,
    reports_keyboard,
)
from telegram_bot.reports.exporter import (
    export_alerts_csv,
    export_holdings_csv,
    export_portfolio_pdf,
    export_sips_csv,
    export_transactions_csv,
)

logger = logging.getLogger(__name__)

PERIOD_DAYS = {
    "1M": 30,
    "3M": 90,
    "6M": 180,
    "1Y": 365,
    "5Y": 1825,
}


STATUS_PLAIN = {
    "LIVE": "live prices",
    "DELAYED": "slightly delayed prices",
    "LAST_CLOSE": "last market-close prices",
    "STALE": "older prices (couldn't refresh)",
    "UNAVAILABLE": "no price data",
}


def describe_rule(rule: Any, symbol: str) -> str:
    """Plain-English sentence for an alert rule."""
    t = rule.rule_type.value
    th = rule.threshold
    pc = rule.threshold_percent
    sym = esc(symbol)
    table = {
        "price_above": f"{sym} goes above ₹{th:,.2f}" if th is not None else "",
        "price_below": f"{sym} falls below ₹{th:,.2f}" if th is not None else "",
        "daily_rise": f"{sym} rises {pc:g}% or more in a day" if pc is not None else "",
        "daily_fall": f"{sym} falls {pc:g}% or more in a day" if pc is not None else "",
        "drawdown_from_peak": f"{sym} is {pc:g}% or more below its 1-year high" if pc is not None else "",
        "rsi_below": f"{sym} has fallen a lot recently (RSI below {th:g})" if th is not None else "",
        "rsi_above": f"{sym} has rallied a lot recently (RSI above {th:g})" if th is not None else "",
        "new_52w_high": f"{sym} hits a new 1-year high",
        "new_52w_low": f"{sym} hits a new 1-year low",
        "ma_crossover": f"{sym} short-term trend turns above its medium-term trend",
        "nav_movement": f"{sym} NAV moves {pc:g}% or more" if pc is not None else "",
    }
    return table.get(t) or f"{sym}: {t}"


def _is_authorized(update: Update) -> bool:
    allowed = get_settings().allowed_chat_id_list
    if not allowed:
        return True
    chat = update.effective_chat
    return bool(chat and chat.id in allowed)


async def _format_portfolio_text() -> str:
    sm = await PortfolioService(get_database()).get_portfolio_summary()
    if sm["net_invested"] <= 0 and sm["current_value"] <= 0:
        return (
            "📊 *Your investments*\n\nNothing here yet.\n"
            "Tap *Add investment* to record something you bought, or use /zsync to import from Zerodha."
        )
    pnl, ret = sm["unrealized_pnl"], sm["return_pct"]
    icon = "🟢" if pnl >= 0 else "🔴"
    word = "Gain" if pnl >= 0 else "Loss"
    day = sm["day_change_pct"]
    xirr = (
        f"About `{sm['xirr_pct']}%` per year (XIRR)"
        if sm.get("xirr_pct") is not None and sm["net_invested"] > 0
        else "Not enough history yet"
    )
    lines = [
        "📊 *Your investments at a glance*",
        f"_Based on {STATUS_PLAIN.get(sm['data_status'], sm['data_status'])}, {sm['as_of']}_",
        "",
        f"💰 You've put in: `₹{sm['net_invested']:,.2f}`",
        f"📈 Worth today: `₹{sm['current_value']:,.2f}`",
        f"{icon} *{word}: ₹{abs(pnl):,.2f} ({ret:+.2f}%)*",
        "",
        f"{'▲' if day >= 0 else '▼'} Today: `{day:+.2f}%`",
        f"📅 Yearly growth rate: {xirr}",
        f"🥧 Split: Stocks/ETFs `{sm['stocks_allocation_pct']}%` · Mutual funds `{sm['funds_allocation_pct']}%`",
    ]
    if abs(sm["realized_pnl"]) > 0:
        lines.append(f"✅ Profit already booked from sales: `₹{sm['realized_pnl']:+,.2f}`")
    lines.append("\n_Not sure what a term means? Tap ❓ below._")
    return "\n".join(lines)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        await update.message.reply_text("⛔ Unauthorized chat ID.")
        return
    await BotStateRepository(get_database()).get_or_create(update.effective_chat.id)
    text = (
        "👋 *Welcome!* I help you keep track of your investments in Indian stocks, ETFs and mutual funds, "
        "and I explain things in plain English.\n\n"
        "*Getting started*\n"
        "1️⃣ Tap *🪁 Sync Zerodha* to import your stocks, ETFs, funds. They're watched automatically\n"
        "2️⃣ Tap *📊 Portfolio* to see how you're doing, and open any holding for a chart\n"
        "3️⃣ Relax. I'll message you at night, once a week, and only during market hours if something big moves\n\n"
        "New to investing? *⋯ More → 📚 Learn* has simple explanations.\n"
        "_I only track and explain, I can't buy or sell anything for you, and this isn't financial advice._"
    )
    await update.message.reply_text(text, reply_markup=home_menu_keyboard(), parse_mode="Markdown")


async def cmd_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    await update.message.reply_text("🏠 *Main Menu*", reply_markup=home_menu_keyboard(), parse_mode="Markdown")


HELP_TEXT = (
    "📖 *What can I do?*\n\n"
    "*See how you're doing*\n"
    "/portfolio — total value, gain or loss\n"
    "/stocks — your stocks and ETFs\n"
    "/funds — your mutual funds\n"
    "/sips — your monthly investments (SIPs)\n\n"
    "*Add things*\n"
    "/add — record something you bought or sold\n"
    "/addsip — record a SIP\n"
    "/addalert — get a message when a price moves\n"
    "/zerodha — import everything from Zerodha\n\n"
    "*Look things up*\n"
    "/price TCS — price of any stock or fund (try a name, e.g. /price parag parikh)\n"
    "/fund parag parikh — is this mutual fund any good? (cost, returns vs index, consistency, risk)\n"
    "/advisor — should I raise or trim my SIPs? (market valuation, falls, gold target)\n"
    "/find — ranked shortlists of good funds by type\n"
    "/ideas — stock ideas worth researching\n"
    "/compare TCS INFY — which did better over 6 months\n"
    "/watchlist — things you're just watching\n"
    "/markets — is the market open? Nifty and Sensex\n\n"
    "*Learn and manage*\n"
    "/learn — plain-English explanations of terms\n"
    "/alerts — your alerts\n"
    "/reports — download PDF / CSV statements\n"
    "/settings — notifications\n"
    "/cancel — stop whatever I'm asking you"
)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    await update.message.reply_text(HELP_TEXT, parse_mode="Markdown")


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🗑 Yes, delete everything", callback_data="reset:confirm")],
         [InlineKeyboardButton("Cancel", callback_data="nav:home")]]
    )
    await update.message.reply_text(
        "⚠️ *Start fresh?*\n"
        "This permanently deletes all your transactions, holdings, SIPs, alerts, "
        "watchlist and saved prices. Your Zerodha login and settings are kept.\n\n"
        "This can't be undone.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


def _learn_keyboard() -> InlineKeyboardMarkup:
    from telegram_bot.glossary import TERMS

    items = [InlineKeyboardButton(t[0], callback_data=f"learn:{k}") for k, t in TERMS.items()]
    rows = [items[i : i + 2] for i in range(0, len(items), 2)]
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return InlineKeyboardMarkup(rows)


async def cmd_learn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    from telegram_bot.glossary import glossary_text

    await update.message.reply_text(glossary_text(), reply_markup=_learn_keyboard(), parse_mode="Markdown")


async def cmd_portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text = await _format_portfolio_text()
    await update.message.reply_text(text, reply_markup=portfolio_keyboard(), parse_mode="Markdown")


async def _edit(query: Any, text: str, **kwargs: Any) -> None:
    """edit_message_text that tolerates Telegram's 'message is not modified' error."""
    try:
        await query.edit_message_text(text, **kwargs)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


# ---------------------------------------------------------------------------
# View builders: each returns (text, keyboard) so slash commands and buttons share them
# ---------------------------------------------------------------------------

async def _detail_keyboard(db: Any, inst: Any, advanced: bool = False) -> InlineKeyboardMarkup:
    watched = any(w.instrument_id == inst.id for w in await WatchlistRepository(db).list_all())
    return asset_detail_keyboard(inst.id, inst.type == InstrumentType.STOCK, advanced=advanced, watched=watched)


async def _position_overlay(db: Any, instrument_id: str) -> Tuple[Any, list]:
    """(average cost, [(date, price)] of your own purchases) to draw on a chart."""
    holding = await PortfolioService(db).holdings.get_by_instrument(instrument_id)
    avg_cost = float(holding.avg_cost) if holding and float(holding.total_units) > 0 else None
    buys = []
    if avg_cost:
        txs = await TransactionRepository(db).list_by_instrument(instrument_id)
        reversed_ids = {t.reversal_of_tx_id for t in txs if t.reversal_of_tx_id}
        for t in txs:
            if (
                t.transaction_type in (TransactionType.BUY, TransactionType.SIP_ALLOTMENT)
                and t.tx_id not in reversed_ids
                and t.source != "zerodha_sync"  # sync adjustments carry the sync day, not a real purchase date
            ):
                buys.append((t.date, float(t.price_or_nav)))
    return avg_cost, buys


async def _holdings_view(kind: str, page: int = 0) -> Tuple[str, Any]:
    db = get_database()
    inst_type = InstrumentType.STOCK if kind == "stocks" else InstrumentType.MUTUAL_FUND
    title = "📈 *Your stocks & ETFs*" if kind == "stocks" else "🏦 *Your mutual funds*"
    instruments = await InstrumentRepository(db).list_all(inst_type)
    if not instruments:
        cmd = "stock" if kind == "stocks" else "fund"
        return f"No {cmd}s yet. Use /add to record a transaction.", home_menu_keyboard()

    summary = await PortfolioService(db).get_portfolio_summary()
    held = {h["instrument_id"]: h for h in summary["holdings"] if h["type"] == inst_type.value}
    # owned first, then watched/registered-only
    instruments.sort(key=lambda i: (i.id not in held, i.symbol))
    start = page * 5
    lines = [title, ""]
    for inst in instruments[start : start + 5]:
        h = held.get(inst.id)
        if h:
            lines.append(
                f"*{esc(inst.symbol)}* — {esc(inst.company_name[:30])}\n"
                f"Qty: `{h['units']:g}` | Avg: `₹{h['avg_cost']:,.2f}` | LTP: `₹{h['ltp']:,.2f}`\n"
                f"{'🟢' if h['unrealized_pnl'] >= 0 else '🔴'} P&L: `₹{h['unrealized_pnl']:+,.2f}` (`{h['return_pct']:+.2f}%`)\n"
            )
        else:
            lines.append(f"*{esc(inst.symbol)}* — {esc(inst.company_name[:30])}\n_not currently held_\n")
    return "\n".join(lines), paginated_instruments_keyboard(instruments, kind, page)


async def _sips_view() -> Tuple[str, Any]:
    svc = PortfolioService(get_database())
    sips = await svc.sips.list_all()
    if not sips:
        return "No SIPs configured. Use /addsip to create one.", home_menu_keyboard()
    lines = ["🔄 *SIP SCHEDULES*"]
    monthly = sum(
        float(s.amount) * {"WEEKLY": 52 / 12, "QUARTERLY": 1 / 3}.get(s.frequency.value, 1)
        for s in sips if s.status == SipStatus.ACTIVE
    )
    if monthly:
        lines.append(f"_Active SIPs total about ₹{monthly:,.0f} a month._")
    lines.append("")
    rows = [[InlineKeyboardButton("🧭 Should I change my SIPs? (advisor)", callback_data="adv:open")]]
    for s in sips:
        summ = await svc.get_sip_summary(s)
        label = s.scheme_name[:18]
        if summ.get("from_holding"):
            ret = f" ({summ['return_pct']:+.1f}%)" if summ.get("return_pct") is not None else ""
            nxt = f"\n  Next instalment: {summ['next_instalment']}" if summ.get("next_instalment") else ""
            lines.append(
                f"• *{esc(summ['scheme_name'][:45])}* (`{summ['status']}`)\n"
                f"  ₹{summ['amount']:,.0f} {summ['frequency'].lower()} on day {s.day_of_month}{nxt}\n"
                f"  You've put in ₹{summ['total_contributed']:,.0f} → worth ₹{summ['current_value']:,.0f}{ret}"
            )
            rows.append([
                InlineKeyboardButton(f"🏅 Check: {label}", callback_data=f"fund:score:{s.instrument_id}"),
                InlineKeyboardButton("📈 Chart", callback_data=f"chart:nav:{s.instrument_id}:1Y"),
            ])
            continue  # amount/pause/cancel are managed on Coin; changing them here would not change the real SIP
        xirr = f"{summ['xirr_pct']}%" if summ["xirr_pct"] is not None else "N/A"
        lines.append(
            f"• *{esc(summ['scheme_name'][:45])}* (`{summ['status']}`)\n"
            f"  ₹{summ['amount']:,.0f} {summ['frequency']} on day {s.day_of_month}\n"
            f"  Allotted: {summ['allotted_count']} | Invested: ₹{summ['total_contributed']:,.0f} | "
            f"Units: {summ['total_units']:g}\n"
            f"  Value: ₹{summ['current_value']:,.2f} | XIRR: {xirr}"
        )
        row = [InlineKeyboardButton(f"➕ Instalment: {label}", callback_data=f"sip:inst:{s.sip_id}")]
        rows.append(row)
        rows.append([InlineKeyboardButton(f"🏅 Check: {label}", callback_data=f"fund:score:{s.instrument_id}")])
        if s.status == SipStatus.ACTIVE:
            rows.append([
                InlineKeyboardButton("⏸ Pause", callback_data=f"sip:pause:{s.sip_id}"),
                InlineKeyboardButton("🛑 Cancel", callback_data=f"sip:cancel:{s.sip_id}"),
            ])
        elif s.status == SipStatus.PAUSED:
            rows.append([
                InlineKeyboardButton("▶️ Resume", callback_data=f"sip:resume:{s.sip_id}"),
                InlineKeyboardButton("🛑 Cancel", callback_data=f"sip:cancel:{s.sip_id}"),
            ])
    if any(s.source == "zerodha" for s in sips):
        lines.append("\n_Amounts and pausing for these SIPs are managed on Zerodha Coin; /zsync refreshes them._")
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _watchlist_view() -> Tuple[str, Any]:
    db = get_database()
    items = await WatchlistRepository(db).list_all()
    if not items:
        return (
            "Your watchlist is empty. Everything you import with *🪁 Sync Zerodha* is watched automatically, "
            "or look up any asset (e.g. /price TCS) and tap *Watch*.",
            home_menu_keyboard(),
        )
    inst_repo = InstrumentRepository(db)
    data_svc = MarketDataService(db)
    lines = ["👀 *WATCHLIST*\n"]
    rows = []
    for item in items:
        inst = await inst_repo.get_by_id(item.instrument_id)
        if not inst:
            continue
        q = await data_svc.get_latest_quote(inst)
        chg = f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else ""
        lines.append(f"• *{esc(inst.symbol)}*: `₹{q.price:,.2f}`{chg} `{q.freshness.value}`")
        rows.append([
            InlineKeyboardButton(f"View {inst.symbol}", callback_data=f"asset:view:{inst.id}"),
            InlineKeyboardButton("❌ Remove", callback_data=f"watch:remove:{inst.id}"),
        ])
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _alerts_view() -> Tuple[str, Any]:
    db = get_database()
    rules = await AlertRepository(db).list_rules()
    if not rules:
        return "No alerts yet. Tap *Set alert* and I'll message you when a price moves.", home_menu_keyboard()
    inst_repo = InstrumentRepository(db)
    lines = ["🔔 *Your alerts*", "_I'll message you when:_", ""]
    rows = []
    for r in rules[:10]:
        inst = await inst_repo.get_by_id(r.instrument_id)
        sym = inst.symbol if inst else r.instrument_id
        state = "✅ on" if r.active else "⏸ off"
        once = " (one time)" if r.repeat_mode.value == "ONCE" else ""
        lines.append(f"• {describe_rule(r, sym)}{once} — {state}")
        rows.append([
            InlineKeyboardButton(f"😴 Pause 24h: {sym}"[:28], callback_data=f"alert:snooze:{r.rule_id}"),
            InlineKeyboardButton("🔕 Turn off" if r.active else "🔔 Turn on", callback_data=f"alert:{'disable' if r.active else 'enable'}:{r.rule_id}"),
            InlineKeyboardButton("🗑", callback_data=f"alert:delete:{r.rule_id}"),
        ])
    rows.append([InlineKeyboardButton("⏰ Add another alert", callback_data="menu:addalert")])
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _settings_view(chat_id: int) -> Tuple[str, Any]:
    s = await BotStateRepository(get_database()).get_or_create(chat_id)
    text = (
        f"⚙️ *SETTINGS*\n"
        f"Notifications: `{'ON' if s.notifications_enabled else 'OFF'}`\n"
        f"Daily summary: `{'ON' if s.daily_summary_enabled else 'OFF'}` (sent on trading days, about 11 pm IST, after fund prices update)\n"
        f"Default chart period: `{s.default_chart_period}`"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"Notifications: {'ON → OFF' if s.notifications_enabled else 'OFF → ON'}", callback_data="settings:toggle_notif")],
            [InlineKeyboardButton(f"Daily summary: {'ON → OFF' if s.daily_summary_enabled else 'OFF → ON'}", callback_data="settings:toggle_summary")],
            [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
        ]
    )
    return text, kb


async def _asset_detail_text(inst: Any, advanced: bool = False) -> str:
    """Quote + position + 52W range + technical indicators for a stock/fund."""
    db = get_database()
    svc = MarketDataService(db)
    quote = await svc.get_latest_quote(inst)
    is_stock = inst.type == InstrumentType.STOCK
    lines = [f"*{esc(inst.symbol)}* — {esc(inst.company_name)}"]
    if inst.type == InstrumentType.MUTUAL_FUND:
        meta = " | ".join(x for x in (inst.plan, inst.option, inst.category) if x)
        if meta:
            lines.append(esc(meta))
    if quote.price > 0:
        chg = f" ({quote.change_pct:+.2f}%)" if quote.change_pct is not None else ""
        label = "Price" if is_stock else "Latest NAV"
        lines.append(f"{label}: `₹{quote.price:,.2f}`{chg}")
        if quote.market_timestamp:
            lines.append(f"As of `{quote.market_timestamp.strftime('%d %b %Y')}` ({STATUS_PLAIN.get(quote.freshness.value, quote.freshness.value)})")
        if not is_stock:
            lines.append("_NAV is published once a day, not intraday._")
    else:
        lines.append("Price unavailable right now.")

    end_d = today_ist()
    start_d = (end_d - timedelta(days=400)).isoformat()
    try:
        if is_stock:
            recs, _, _ = await svc.get_historical_prices(inst, start_d, end_d.isoformat())
            dates, closes = [r.date for r in recs], [r.close for r in recs]
        else:
            recs, _, _ = await svc.get_historical_navs(inst, start_d, end_d.isoformat())
            dates, closes = [r.date for r in recs], [r.nav for r in recs]
        snap = compute_indicator_snapshot(inst.id, dates, closes) if closes else None
    except Exception as exc:  # detail view must still render without history
        logger.info("Indicator calc failed for %s: %s", inst.id, exc)
        snap = None
    if snap:
        if snap.high_52w and snap.low_52w and quote.price > 0:
            from_high = (quote.price - snap.high_52w) / snap.high_52w * 100.0
            rng = f"1-year range: `₹{snap.low_52w:,.2f}` to `₹{snap.high_52w:,.2f}`"
            if from_high > -1:
                note = "right near its 1-year high"
            else:
                note = f"{abs(from_high):.0f}% below its 1-year high"
            lines.append(f"{rng} — {note}")
        if advanced:
            lines.append("")
            lines.append("*Advanced indicators*")
            smas = [f"{n}-day `{v:,.1f}`" for n, v in (("20", snap.sma_20), ("50", snap.sma_50), ("200", snap.sma_200)) if v]
            if smas:
                lines.append("Average price: " + ", ".join(smas))
                if snap.sma_200 and quote.price > 0:
                    lines.append(
                        "Price is above its 200-day average (long-term trend up)."
                        if quote.price >= snap.sma_200
                        else "Price is below its 200-day average (long-term trend weak)."
                    )
            if snap.rsi_14 is not None:
                mood = "rallied a lot recently" if snap.rsi_14 >= 70 else ("fallen a lot recently" if snap.rsi_14 <= 30 else "no extreme recent move")
                lines.append(f"RSI `{snap.rsi_14:.0f}` — {mood}")
            if snap.volatility_annual is not None:
                lines.append(f"Ups and downs (volatility): `{snap.volatility_annual * 100:.0f}%` a year")
            lines.append("_These are hints about the past, not predictions._")
    holding = await PortfolioService(db).holdings.get_by_instrument(inst.id)
    if holding and float(holding.total_units) > 0 and quote.price > 0:
        units = float(holding.total_units)
        value = units * quote.price
        pnl = value - float(holding.total_invested)
        lines.append(
            f"\n*You own* `{units:g}` units, bought at an average of `₹{float(holding.avg_cost):,.2f}`\n"
            f"Worth `₹{value:,.2f}` now → {'🟢 gain' if pnl >= 0 else '🔴 loss'} of `₹{abs(pnl):,.2f}`"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Slash commands
# ---------------------------------------------------------------------------

async def cmd_stocks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _holdings_view("stocks")
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_funds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _holdings_view("funds")
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_sips(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _sips_view()
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _watchlist_view()
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_markets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    from backend.app.utils.market_calendar import is_market_open, is_trading_day, now_ist

    now = now_ist()
    status = "OPEN (Regular Session)" if is_market_open(now) else ("CLOSED (Trading Day)" if is_trading_day(now.date()) else "HOLIDAY / WEEKEND")
    lines = [
        "🏛️ *INDIAN MARKETS (NSE/BSE)*",
        f"IST Time: `{now.strftime('%d %b %Y, %I:%M %p')}`",
        f"Session: `{status}`",
        "",
    ]
    from backend.app.data_sources.yahoo_provider import YahooFinanceProvider

    yahoo = YahooFinanceProvider()
    for label, sym in (("NIFTY 50", "^NSEI"), ("SENSEX", "^BSESN"), ("NIFTY BANK", "^NSEBANK")):
        try:
            q = await yahoo.get_quote(
                Instrument(_id=f"index_{sym}", type=InstrumentType.STOCK, symbol=sym, company_name=label,
                           provider_symbols={"yahoo": sym})
            )
            chg = f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else ""
            lines.append(f"{label}: `{q.price:,.2f}`{chg}")
        except Exception:
            lines.append(f"{label}: unavailable")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _alerts_view()
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_reports(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    await update.message.reply_text("📄 *REPORTS & EXPORTS*\nChoose a format:", reply_markup=reports_keyboard(), parse_mode="Markdown")


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = await _settings_view(update.effective_chat.id)
    await update.message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: `/price RELIANCE` or `/price 119551`", parse_mode="Markdown")
        return
    q_txt = " ".join(context.args).strip()
    inst = await InstrumentResolver(get_database()).resolve_any(q_txt)
    if not inst:
        await update.message.reply_text(f"Couldn't find a stock or fund matching `{q_txt}`.", parse_mode="Markdown")
        return
    await update.message.reply_text(
        await _asset_detail_text(inst),
        reply_markup=await _detail_keyboard(get_database(), inst),
        parse_mode="Markdown",
    )


VERDICT_ICON = {"Strong": "✅", "Good": "🟢", "Average": "🟡", "Weak, worth reviewing": "🔴"}


def scorecard_text(card: Dict[str, Any]) -> str:
    """Plain-English fund scorecard (legacy Markdown)."""
    meta = " · ".join(
        x for x in (
            (card.get("category") or "").split(" - ")[-1] or None,
            f"{card['age_years']:.0f} years old" if card.get("age_years") else None,
            f"{card['plan']} plan" if card.get("plan") else None,
        ) if x
    )
    lines = [f"🏅 *{esc(card['name'])}*", esc(meta), ""]
    if card["verdict"] in VERDICT_ICON:
        lines.append(f"{VERDICT_ICON[card['verdict']]} *{esc(card['verdict'])}* — passes {card['passed']} of {card['total']} checks")
    else:
        lines.append(f"ℹ️ *{esc(card['verdict'])}*")
    if card.get("verdict_reason"):
        lines.append(f"_{esc(card['verdict_reason'])}_")
    lines.append("")
    for c in card["checks"]:
        mark = "✅" if c["ok"] else ("⚠️" if c["ok"] is False else "➖")
        lines.append(f"{mark} *{esc(c['title'])}*\n    {esc(c['detail'])}")
    ret, bret = card.get("returns") or {}, card.get("bench_returns") or {}
    if any(v is not None for v in ret.values()):
        lines += ["", "*Returns per year*"]
        for k in ("1Y", "3Y", "5Y"):
            if ret.get(k) is not None:
                vs = f"   _({esc(card['benchmark'])}: {bret[k]:.1f}%)_" if bret.get(k) is not None else ""
                lines.append(f"{k}: `{ret[k]:.1f}%`{vs}")
    roll = card.get("rolling_3y")
    if roll:
        lines.append(f"Any 3-year stretch: typically `{roll['median']:.0f}%` a year, worst `{roll['worst']:.0f}%`")
    risk = card.get("risk") or {}
    if risk.get("max_drawdown_3y"):
        lines.append(f"Biggest fall in the last 3 years: `{risk['max_drawdown_3y']:.0f}%`")
    saving = (card.get("cost") or {}).get("annual_saving_inr")
    if saving:
        lines.append(f"💡 Switching to Direct could save about `₹{saving:,.0f}` a year on your holding.")
    if card.get("bench_yield_pct"):
        lines.append(f"_Benchmark includes an assumed {card['bench_yield_pct']:g}% a year of dividends, since index prices leave them out._")
    lines.append("\n_Past returns don't guarantee future ones. A screening aid, not advice._")
    return "\n".join(lines)


def scorecard_keyboard(instrument_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📈 5Y chart", callback_data=f"chart:nav:{instrument_id}:5Y"),
            InlineKeyboardButton("👀 Watch", callback_data=f"watch:add:{instrument_id}"),
        ],
        [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
    ])


async def _send_scorecard(message: Any, inst: Any) -> None:
    from backend.app.services.scorecard_service import ScorecardService

    if inst.type != InstrumentType.MUTUAL_FUND:
        await message.reply_text("Scorecards are for mutual funds. For a stock, use /price and the chart.")
        return
    wait = await message.reply_text("⏳ Crunching the fund's full history…")
    try:
        card = await ScorecardService(get_database()).scorecard(inst)
        text = scorecard_text(card)
    except Exception as exc:
        logger.warning("Scorecard failed for %s: %s", inst.id, exc)
        await wait.edit_text("Couldn't build the scorecard right now (data source unavailable). Try again in a bit.")
        return
    await wait.edit_text(text, reply_markup=scorecard_keyboard(inst.id), parse_mode="Markdown")


async def cmd_fund(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: `/fund parag parikh flexi cap` (a name or scheme code).\n"
            "I'll check cost, returns vs the index, consistency and risk, and explain each in plain English.",
            parse_mode="Markdown",
        )
        return
    q_txt = " ".join(context.args).strip()
    resolver = InstrumentResolver(get_database())
    inst = await (resolver.ensure_fund(q_txt) if q_txt.isdigit() else resolver.resolve_fund_by_name(q_txt))
    if not inst:
        await update.message.reply_text(f"Couldn't find a mutual fund matching `{esc(q_txt)}`.", parse_mode="Markdown")
        return
    await _send_scorecard(update.message, inst)


async def cmd_compare(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: `/compare RELIANCE TCS`", parse_mode="Markdown")
        return
    db = get_database()
    resolver = InstrumentResolver(db)
    data_svc = MarketDataService(db)
    end_d = today_ist().isoformat()
    start_d = (today_ist() - timedelta(days=180)).isoformat()
    series_map: Dict[str, Tuple[list[str], list[float]]] = {}
    missing = []
    for sym in context.args[:4]:
        inst = await resolver.resolve_any(sym)
        if not inst:
            missing.append(sym)
            continue
        if inst.type == InstrumentType.STOCK:
            recs, _, _ = await data_svc.get_historical_prices(inst, start_d, end_d)
            series_map[inst.symbol] = ([r.date for r in recs], [r.close for r in recs])
        else:
            recs, _, _ = await data_svc.get_historical_navs(inst, start_d, end_d)
            series_map[inst.symbol] = ([r.date for r in recs], [r.nav for r in recs])
    series_map = {k: v for k, v in series_map.items() if len(v[0]) >= 2}
    if len(series_map) < 2:
        extra = f" (not found: {', '.join(missing)})" if missing else ""
        await update.message.reply_text(f"Need at least 2 instruments with historical data to compare.{extra}")
        return
    img = render_comparison_chart(series_map, "6M")
    await update.message.reply_photo(photo=img, caption="Normalized Growth of ₹100 (6M)")


async def _sip_action(query: Any, action: str, sip_id: str) -> None:
    db = get_database()
    svc = PortfolioService(db)
    if action in ("pause", "resume", "cancel"):
        status = {"pause": SipStatus.PAUSED, "resume": SipStatus.ACTIVE, "cancel": SipStatus.CANCELLED}[action]
        await svc.set_sip_status(sip_id, status)
    elif action == "inst":
        sip = await svc.sips.get_by_id(sip_id)
        if not sip:
            await query.message.reply_text("SIP not found.")
            return
        if sip.status != SipStatus.ACTIVE:
            await query.message.reply_text(f"SIP is {sip.status.value}; resume it before recording an instalment.")
            return
        inst = await svc.instruments.get_by_id(sip.instrument_id)
        quote = await MarketDataService(db).get_latest_quote(inst)
        if quote.price <= 0:
            await query.message.reply_text("NAV unavailable right now; try again later.")
            return
        today = today_ist().isoformat()
        await svc.record_sip_instalment(
            sip_id, scheduled_date=today, debit_date=today, allotment_date=today, nav=Decimal(str(quote.price))
        )
        await query.message.reply_text(
            f"✅ Recorded ₹{Decimal(sip.amount):,.0f} instalment at NAV ₹{quote.price:,.4f}.", parse_mode="Markdown"
        )
    text, kb = await _sips_view()
    await _edit(query, text, reply_markup=kb, parse_mode="Markdown")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    db = get_database()

    if data == "nav:home":
        await _edit(query, "🏠 *Main Menu*", reply_markup=home_menu_keyboard(), parse_mode="Markdown")
        return

    if data == "reset:confirm":
        from backend.app.services.reset import reset_data

        counts = await reset_data(db)
        await _edit(
            query,
            f"✅ All data cleared ({sum(counts.values())} records). You're starting fresh.\n"
            "Use /add to record an investment or /zsync to import from Zerodha.",
        )
        return

    if data == "nav:help":
        await _edit(query, HELP_TEXT, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="nav:home")]]), parse_mode="Markdown")
        return

    if data == "learn:menu":
        from telegram_bot.glossary import glossary_text

        await _edit(query, glossary_text(), reply_markup=_learn_keyboard(), parse_mode="Markdown")
        return

    if data.startswith("learn:"):
        from telegram_bot.glossary import TERMS

        title, body = TERMS.get(data.split(":", 1)[1], ("", ""))
        if title:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ All terms", callback_data="learn:menu")]])
            await _edit(query, f"*{esc(title)}*\n\n{body}", reply_markup=kb, parse_mode="Markdown")
        return

    if data == "menu:price":
        await query.message.reply_text(
            "🔎 Type /price followed by a name or ticker, for example:\n/price TCS\n/price parag parikh\n/price NIFTYBEES\n\n"
            "Want to know if a *fund* is any good? Use /fund, e.g. /fund parag parikh flexi cap",
            parse_mode="Markdown",
        )
        return

    if data.startswith("fund:score:"):
        inst = await InstrumentRepository(db).get_by_id(data.split(":", 2)[2])
        if not inst:
            await query.message.reply_text("Fund not found.")
            return
        await _send_scorecard(query.message, inst)
        return

    if data == "menu:more":
        await _edit(query, "⋯ *More*", reply_markup=more_menu_keyboard(), parse_mode="Markdown")
        return

    if data == "menu:zsync":
        from telegram_bot.handlers.zerodha import cmd_zsync

        await cmd_zsync(update, context)
        return

    if data == "menu:zerodha":
        from telegram_bot.handlers.zerodha import cmd_zerodha

        await cmd_zerodha(update, context)
        return

    if data.startswith("asset:adv:"):
        inst = await InstrumentRepository(db).get_by_id(data.split(":", 2)[2])
        if inst:
            await _edit(
                query,
                await _asset_detail_text(inst, advanced=True),
                reply_markup=await _detail_keyboard(db, inst, advanced=True),
                parse_mode="Markdown",
            )
        return

    if data == "nav:portfolio":
        await _edit(query, await _format_portfolio_text(), reply_markup=portfolio_keyboard(), parse_mode="Markdown")
        return

    if data.startswith("nav:stocks:") or data.startswith("nav:funds:"):
        _, kind, page_str = data.split(":")
        text, kb = await _holdings_view(kind, int(page_str))
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "nav:sips":
        text, kb = await _sips_view()
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "nav:watchlist":
        text, kb = await _watchlist_view()
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "nav:alerts":
        text, kb = await _alerts_view()
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "nav:settings":
        text, kb = await _settings_view(update.effective_chat.id)
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "nav:reports":
        await _edit(query, "📄 *REPORTS & EXPORTS*", reply_markup=reports_keyboard(), parse_mode="Markdown")
        return

    if data.startswith("settings:toggle_"):
        repo = BotStateRepository(db)
        s = await repo.get_or_create(update.effective_chat.id)
        if data == "settings:toggle_notif":
            s.notifications_enabled = not s.notifications_enabled
        else:
            s.daily_summary_enabled = not s.daily_summary_enabled
        await repo.upsert(s)
        text, kb = await _settings_view(update.effective_chat.id)
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data.startswith("asset:view:"):
        inst = await InstrumentRepository(db).get_by_id(data.split(":", 2)[2])
        if not inst:
            await _edit(query, "Instrument not found.")
            return
        await _edit(
            query,
            await _asset_detail_text(inst),
            reply_markup=await _detail_keyboard(db, inst),
            parse_mode="Markdown",
        )
        return

    if data.startswith("asset:alert:"):
        await query.message.reply_text("Tap /addalert and type this stock or fund's name.")
        return

    if data.startswith("asset:tx:"):
        await query.message.reply_text("Use /add to record a transaction.")
        return

    if data.startswith("watch:add:") or data.startswith("watch:remove_detail:"):
        inst_id = data.split(":", 2)[2]
        repo = WatchlistRepository(db)
        if data.startswith("watch:add:"):
            await repo.add(WatchlistItem(instrument_id=inst_id))
        else:
            await repo.remove(inst_id)
        inst = await InstrumentRepository(db).get_by_id(inst_id)
        if inst:  # redraw the detail card so the button flips Watch <-> Stop watching
            await _edit(
                query,
                await _asset_detail_text(inst),
                reply_markup=await _detail_keyboard(db, inst),
                parse_mode="Markdown",
            )
        return

    if data.startswith("watch:remove:"):
        await WatchlistRepository(db).remove(data.split(":", 2)[2])
        text, kb = await _watchlist_view()
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data.startswith("sip:"):
        _, action, sip_id = data.split(":", 2)
        await _sip_action(query, action, sip_id)
        return

    if data.startswith("alert:"):
        _, action, rule_id = data.split(":", 2)
        engine = AlertEngine(db)
        if action == "snooze":
            await engine.snooze_rule(rule_id, hours=24)
            await query.message.reply_text(f"😴 Rule `{rule_id}` snoozed for 24h.", parse_mode="Markdown")
        elif action == "disable":
            await engine.disable_rule(rule_id)
            await query.message.reply_text(f"🔕 Rule `{rule_id}` disabled.", parse_mode="Markdown")
        elif action == "enable":
            repo = AlertRepository(db)
            rule = await repo.get_rule(rule_id)
            if rule:
                rule.active = True
                rule.state = AlertState.ARMED
                await repo.upsert_rule(rule)
        elif action == "delete":
            await AlertRepository(db).delete_rule(rule_id)
        # refresh list if the button came from the alerts list
        if query.message and query.message.text and query.message.text.startswith("🔔 Your alerts"):
            text, kb = await _alerts_view()
            await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
        return

    if data == "chart:allocation":
        summ = await PortfolioService(db).get_portfolio_summary()
        if summ["current_value"] <= 0:
            await query.message.reply_text("No holdings yet — add a transaction with /add first.")
            return
        img = render_allocation_chart(summ["stocks_value"], summ["funds_value"])
        await query.message.reply_photo(photo=img, caption="Portfolio Asset Allocation")
        return

    if data == "chart:portfolio_history":
        snaps = await SnapshotRepository(db).list_all()
        if not snaps:
            await PortfolioService(db).save_daily_snapshot()
            snaps = await SnapshotRepository(db).list_all()
        if len(snaps) < 2:
            await query.message.reply_text("Only one daily snapshot exists so far; history builds up day by day.")
            return
        img = render_portfolio_history_chart(snaps)
        await query.message.reply_photo(photo=img, caption="Portfolio Valuation History")
        return

    if data.startswith("chart:"):
        parts = data.split(":")
        chart_kind, inst_id, period = parts[1], parts[2], parts[3]
        inst = await InstrumentRepository(db).get_by_id(inst_id)
        if not inst:
            await query.message.reply_text("Instrument not found.")
            return
        avg_cost, buys = await _position_overlay(db, inst_id)
        days = PERIOD_DAYS.get(period, 180)
        end_d = today_ist().isoformat()
        start_d = (today_ist() - timedelta(days=days)).isoformat()
        svc = MarketDataService(db)
        if inst.type == InstrumentType.STOCK:
            recs, freshness, _ = await svc.get_historical_prices(inst, start_d, end_d)
            dates = [r.date for r in recs]
            closes = [r.close for r in recs]
            highs = [r.high for r in recs]
            lows = [r.low for r in recs]
        else:
            recs, freshness, _ = await svc.get_historical_navs(inst, start_d, end_d)
            dates = [r.date for r in recs]
            closes = [r.nav for r in recs]
            highs, lows = None, None
        if len(dates) < 2:
            await query.message.reply_text(f"No historical data available for {inst.symbol} ({freshness.value}).")
            return
        if chart_kind == "tech":
            img = render_technical_chart(inst.symbol, dates, closes, period, freshness.value)
        elif chart_kind == "drawdown":
            img = render_drawdown_chart(inst.symbol, dates, closes)
        elif chart_kind == "nav":
            img = render_nav_chart(
                inst.company_name, inst.scheme_code or inst.symbol, dates, closes, period, freshness.value,
                avg_cost=avg_cost, buys=buys,
            )
        else:
            img = render_price_chart(
                inst.symbol, dates, closes, period, freshness.value, highs, lows, avg_cost=avg_cost, buys=buys
            )
        label = inst.symbol if inst.type == InstrumentType.STOCK else inst.company_name[:40]
        await query.message.reply_photo(photo=img, caption=chart_caption(label, period, dates, closes, avg_cost))
        return

    if data.startswith("report:"):
        rep_type = data.split(":")[1]
        if rep_type == "pdf":
            summ = await PortfolioService(db).get_portfolio_summary()
            await query.message.reply_document(document=export_portfolio_pdf(summ), filename="portfolio_report.pdf")
        elif rep_type == "holdings_csv":
            summ = await PortfolioService(db).get_portfolio_summary()
            await query.message.reply_document(document=export_holdings_csv(summ), filename="holdings.csv")
        elif rep_type == "tx_csv":
            txs = await TransactionRepository(db).list_all()
            await query.message.reply_document(document=export_transactions_csv(txs), filename="transactions.csv")
        elif rep_type == "alerts_csv":
            evts = await AlertRepository(db).list_events()
            await query.message.reply_document(document=export_alerts_csv(evts), filename="alerts.csv")
        elif rep_type == "sips_csv":
            sips = await PortfolioService(db).sips.list_all()
            await query.message.reply_document(document=export_sips_csv(sips), filename="sips.csv")
        return
