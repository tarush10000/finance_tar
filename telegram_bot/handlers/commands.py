"""Telegram slash commands and inline callback handlers."""

import logging
from datetime import timedelta
from typing import Any, Dict, Tuple

from telegram import Update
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
from backend.app.models.schemas import InstrumentType, WatchlistItem
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist
from telegram_bot.charts.generator import (
    render_allocation_chart,
    render_comparison_chart,
    render_drawdown_chart,
    render_nav_chart,
    render_portfolio_history_chart,
    render_price_chart,
    render_technical_chart,
)
from telegram_bot.keyboards.menus import (
    asset_detail_keyboard,
    home_menu_keyboard,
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


def _is_authorized(update: Update) -> bool:
    allowed = get_settings().allowed_chat_id_list
    if not allowed:
        return True
    chat = update.effective_chat
    return bool(chat and chat.id in allowed)


async def _format_portfolio_text() -> str:
    summary = await PortfolioService(get_database()).get_portfolio_summary()
    xirr_str = f"{summary['xirr_pct']}%" if summary.get("xirr_pct") is not None else "N/A"
    return (
        f"📊 *YOUR PORTFOLIO*\n"
        f"As of: `{summary['as_of']}`\n"
        f"Data status: `{summary['data_status']}`\n\n"
        f"Current value: `₹{summary['current_value']:,.2f}`\n"
        f"Net invested: `₹{summary['net_invested']:,.2f}`\n"
        f"Unrealized P&L: `₹{summary['unrealized_pnl']:+,.2f}`\n"
        f"Realized P&L: `₹{summary['realized_pnl']:+,.2f}`\n"
        f"Return: `{summary['return_pct']:+.2f}%`\n"
        f"Portfolio XIRR: `{xirr_str}`\n\n"
        f"*Allocation*\n"
        f"Stocks: `{summary['stocks_allocation_pct']}%` | Mutual funds: `{summary['funds_allocation_pct']}%`\n"
        f"Today's change: `{summary['day_change_pct']:+.2f}%`"
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        await update.message.reply_text("⛔ Unauthorized chat ID.")
        return
    await BotStateRepository(get_database()).get_or_create(update.effective_chat.id)
    text = (
        "👋 *Welcome to Investment Monitor*\n"
        "Personal deterministic tracker for Indian Stocks, Mutual Funds & SIPs.\n\n"
        f"Your Chat ID: `{update.effective_chat.id}`\n"
        "Use the menu below or `/help` for commands."
    )
    await update.message.reply_text(text, reply_markup=home_menu_keyboard(), parse_mode="Markdown")


async def cmd_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    await update.message.reply_text("🏠 *Main Menu*", reply_markup=home_menu_keyboard(), parse_mode="Markdown")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text = (
        "📖 *Available Commands*\n"
        "`/start`, `/home` — Main menu\n"
        "`/portfolio` — Portfolio overview & XIRR\n"
        "`/stocks` — Stock holdings\n"
        "`/funds` — Mutual fund holdings\n"
        "`/sips` — SIP schedules & instalments\n"
        "`/watchlist` — Monitored assets\n"
        "`/markets` — Market session status\n"
        "`/alerts` — Active alert rules\n"
        "`/reports` — PDF & CSV exports\n"
        "`/add` — Guided transaction wizard\n"
        "`/addsip` — Guided SIP wizard\n"
        "`/addalert` — Guided alert wizard\n"
        "`/price <SYMBOL>` — Quick quote & chart\n"
        "`/compare <SYM1> <SYM2>` — Normalized ₹100 comparison\n"
        "`/settings` — Notification preferences"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text = await _format_portfolio_text()
    await update.message.reply_text(text, reply_markup=portfolio_keyboard(), parse_mode="Markdown")


async def cmd_stocks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    stocks = await InstrumentRepository(get_database()).list_all(InstrumentType.STOCK)
    if not stocks:
        await update.message.reply_text("No stocks registered yet. Use `/add` to record a stock transaction.", parse_mode="Markdown")
        return
    await update.message.reply_text(
        "📈 *STOCK HOLDINGS & REGISTRY*",
        reply_markup=paginated_instruments_keyboard(stocks, "stocks", 0),
        parse_mode="Markdown",
    )


async def cmd_funds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    funds = await InstrumentRepository(get_database()).list_all(InstrumentType.MUTUAL_FUND)
    if not funds:
        await update.message.reply_text("No mutual funds registered yet. Use `/add` to record a fund transaction.", parse_mode="Markdown")
        return
    await update.message.reply_text(
        "🏦 *MUTUAL FUNDS*",
        reply_markup=paginated_instruments_keyboard(funds, "funds", 0),
        parse_mode="Markdown",
    )


async def cmd_sips(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    svc = PortfolioService(get_database())
    sips = await svc.sips.list_all()
    if not sips:
        await update.message.reply_text("No SIPs configured. Use `/addsip` to create one.", parse_mode="Markdown")
        return
    lines = ["🔄 *SIP SCHEDULES*\n"]
    for s in sips:
        summ = await svc.get_sip_summary(s)
        xirr = f"{summ['xirr_pct']}%" if summ["xirr_pct"] is not None else "N/A"
        lines.append(
            f"• *{summ['scheme_name']}* (`{summ['status']}`)\n"
            f"  ₹{summ['amount']:,.0f} {summ['frequency']} | Allotted: {summ['allotted_count']} | Value: ₹{summ['current_value']:,.2f} | XIRR: {xirr}"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    db = get_database()
    items = await WatchlistRepository(db).list_all()
    if not items:
        await update.message.reply_text("Your watchlist is empty. Open any asset and tap *Watch*.", parse_mode="Markdown")
        return
    inst_repo = InstrumentRepository(db)
    data_svc = MarketDataService(db)
    lines = ["👀 *WATCHLIST*\n"]
    for item in items:
        inst = await inst_repo.get_by_id(item.instrument_id)
        if not inst:
            continue
        q = await data_svc.get_latest_quote(inst)
        lines.append(f"• *{inst.symbol}*: `₹{q.price:,.2f}` (`{q.freshness.value}`)")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_markets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    from backend.app.utils.market_calendar import is_market_open, is_trading_day, now_ist

    now = now_ist()
    status = "OPEN (Regular Session)" if is_market_open(now) else ("CLOSED (Trading Day)" if is_trading_day(now.date()) else "HOLIDAY / WEEKEND")
    await update.message.reply_text(
        f"🏛️ *INDIAN MARKETS (NSE/BSE)*\nIST Time: `{now.strftime('%d %b %Y, %I:%M %p')}`\nSession: `{status}`",
        parse_mode="Markdown",
    )


async def cmd_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    rules = await AlertRepository(get_database()).list_rules()
    if not rules:
        await update.message.reply_text("No alert rules yet. Use `/addalert` to create one.", parse_mode="Markdown")
        return
    lines = ["🔔 *ALERT RULES*\n"]
    for r in rules[:15]:
        val = r.threshold if r.threshold is not None else (f"{r.threshold_percent}%" if r.threshold_percent is not None else "")
        lines.append(f"• `{r.rule_id}` | {r.instrument_id} | `{r.rule_type.value}` {val} | Active: `{r.active}` | State: `{r.state.value}`")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_reports(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    await update.message.reply_text("📄 *REPORTS & EXPORTS*\nChoose a format:", reply_markup=reports_keyboard(), parse_mode="Markdown")


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    s = await BotStateRepository(get_database()).get_or_create(update.effective_chat.id)
    await update.message.reply_text(
        f"⚙️ *SETTINGS*\n"
        f"Notifications: `{'ON' if s.notifications_enabled else 'OFF'}`\n"
        f"Daily summary: `{'ON' if s.daily_summary_enabled else 'OFF'}` at `{s.daily_summary_time} IST`\n"
        f"Default chart period: `{s.default_chart_period}`",
        parse_mode="Markdown",
    )


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: `/price RELIANCE` or `/price 119551`", parse_mode="Markdown")
        return
    q_txt = " ".join(context.args).strip()
    db = get_database()
    matches = await InstrumentRepository(db).find_by_symbol_or_code(q_txt)
    if not matches:
        await update.message.reply_text(f"No registered instrument found for `{q_txt}`.", parse_mode="Markdown")
        return
    inst = matches[0]
    quote = await MarketDataService(db).get_latest_quote(inst)
    is_stock = inst.type == InstrumentType.STOCK
    chg = f"{quote.change_pct:+.2f}%" if quote.change_pct is not None else "N/A"
    await update.message.reply_text(
        f"*{inst.symbol}* — {inst.company_name}\n"
        f"Price/NAV: `₹{quote.price:,.2f}` ({chg})\n"
        f"Status: `{quote.freshness.value}` | Source: `{quote.source}`",
        reply_markup=asset_detail_keyboard(inst.id, is_stock),
        parse_mode="Markdown",
    )


async def cmd_compare(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: `/compare RELIANCE TCS`", parse_mode="Markdown")
        return
    db = get_database()
    inst_repo = InstrumentRepository(db)
    data_svc = MarketDataService(db)
    end_d = today_ist().isoformat()
    start_d = (today_ist() - timedelta(days=180)).isoformat()
    series_map: Dict[str, Tuple[list[str], list[float]]] = {}
    for sym in context.args[:4]:
        matches = await inst_repo.find_by_symbol_or_code(sym)
        if not matches:
            continue
        inst = matches[0]
        if inst.type == InstrumentType.STOCK:
            recs, _, _ = await data_svc.get_historical_prices(inst, start_d, end_d)
            series_map[inst.symbol] = ([r.date for r in recs], [r.close for r in recs])
        else:
            recs, _, _ = await data_svc.get_historical_navs(inst, start_d, end_d)
            series_map[inst.symbol] = ([r.date for r in recs], [r.nav for r in recs])
    if len(series_map) < 2:
        await update.message.reply_text("Need at least 2 instruments with historical data to compare.")
        return
    img = render_comparison_chart(series_map, "6M")
    await update.message.reply_photo(photo=img, caption="Normalized Growth of ₹100 (6M)")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data
    db = get_database()

    if data == "nav:home":
        await query.edit_message_text("🏠 *Main Menu*", reply_markup=home_menu_keyboard(), parse_mode="Markdown")
        return

    if data == "nav:portfolio":
        text = await _format_portfolio_text()
        await query.edit_message_text(text, reply_markup=portfolio_keyboard(), parse_mode="Markdown")
        return

    if data.startswith("nav:stocks:") or data.startswith("nav:funds:"):
        _, kind, page_str = data.split(":")
        inst_type = InstrumentType.STOCK if kind == "stocks" else InstrumentType.MUTUAL_FUND
        items = await InstrumentRepository(db).list_all(inst_type)
        await query.edit_message_text(
            f"{'📈 STOCKS' if kind == 'stocks' else '🏦 MUTUAL FUNDS'}",
            reply_markup=paginated_instruments_keyboard(items, kind, int(page_str)),
        )
        return

    if data == "nav:reports":
        await query.edit_message_text("📄 *REPORTS & EXPORTS*", reply_markup=reports_keyboard(), parse_mode="Markdown")
        return

    if data.startswith("asset:view:"):
        inst_id = data.split(":", 2)[2]
        inst = await InstrumentRepository(db).get_by_id(inst_id)
        if not inst:
            await query.edit_message_text("Instrument not found.")
            return
        quote = await MarketDataService(db).get_latest_quote(inst)
        is_stock = inst.type == InstrumentType.STOCK
        await query.edit_message_text(
            f"*{inst.symbol}* — {inst.company_name}\nLatest: `₹{quote.price:,.2f}` (`{quote.freshness.value}`)",
            reply_markup=asset_detail_keyboard(inst.id, is_stock),
            parse_mode="Markdown",
        )
        return

    if data.startswith("watch:add:"):
        inst_id = data.split(":", 2)[2]
        await WatchlistRepository(db).add(WatchlistItem(instrument_id=inst_id))
        await query.message.reply_text(f"👀 Added `{inst_id}` to watchlist.", parse_mode="Markdown")
        return

    if data.startswith("alert:snooze:"):
        rule_id = data.split(":", 2)[2]
        await AlertEngine(db).snooze_rule(rule_id, hours=24)
        await query.message.reply_text(f"😴 Rule `{rule_id}` snoozed for 24h.", parse_mode="Markdown")
        return

    if data.startswith("alert:disable:"):
        rule_id = data.split(":", 2)[2]
        await AlertEngine(db).disable_rule(rule_id)
        await query.message.reply_text(f"🔕 Rule `{rule_id}` disabled.", parse_mode="Markdown")
        return

    if data == "chart:allocation":
        summ = await PortfolioService(db).get_portfolio_summary()
        img = render_allocation_chart(summ["stocks_value"], summ["funds_value"])
        await query.message.reply_photo(photo=img, caption="Portfolio Asset Allocation")
        return

    if data == "chart:portfolio_history":
        snaps = await SnapshotRepository(db).list_all()
        if not snaps:
            await query.message.reply_text("No portfolio snapshots saved yet.")
            return
        img = render_portfolio_history_chart(snaps)
        await query.message.reply_photo(photo=img, caption="Portfolio Valuation History")
        return

    if data.startswith("chart:"):
        parts = data.split(":")
        chart_kind, inst_id, period = parts[1], parts[2], parts[3]
        inst = await InstrumentRepository(db).get_by_id(inst_id)
        if not inst:
            return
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
        if not dates:
            await query.message.reply_text(f"No historical data available for {inst.symbol} ({freshness.value}).")
            return
        if chart_kind == "tech":
            img = render_technical_chart(inst.symbol, dates, closes, period, freshness.value)
        elif chart_kind == "drawdown":
            img = render_drawdown_chart(inst.symbol, dates, closes)
        elif chart_kind == "nav":
            img = render_nav_chart(inst.company_name, inst.scheme_code or inst.symbol, dates, closes, period, freshness.value)
        else:
            img = render_price_chart(inst.symbol, dates, closes, period, freshness.value, highs, lows)
        await query.message.reply_photo(photo=img, caption=f"{inst.symbol} — {period} ({freshness.value})")
        return

    if data.startswith("report:"):
        rep_type = data.split(":")[1]
        if rep_type == "pdf":
            summ = await PortfolioService(db).get_portfolio_summary()
            pdf = export_portfolio_pdf(summ)
            await query.message.reply_document(document=pdf, filename="portfolio_report.pdf")
        elif rep_type == "holdings_csv":
            summ = await PortfolioService(db).get_portfolio_summary()
            csv_buf = export_holdings_csv(summ)
            await query.message.reply_document(document=csv_buf, filename="holdings.csv")
        elif rep_type == "tx_csv":
            txs = await TransactionRepository(db).list_all()
            csv_buf = export_transactions_csv(txs)
            await query.message.reply_document(document=csv_buf, filename="transactions.csv")
        elif rep_type == "alerts_csv":
            evts = await AlertRepository(db).list_events()
            csv_buf = export_alerts_csv(evts)
            await query.message.reply_document(document=csv_buf, filename="alerts.csv")
        elif rep_type == "sips_csv":
            sips = await PortfolioService(db).sips.list_all()
            csv_buf = export_sips_csv(sips)
            await query.message.reply_document(document=csv_buf, filename="sips.csv")
