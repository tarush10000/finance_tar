"""Telegram bot entrypoint (supports both local long polling and Vercel webhook)."""

import logging
import sys
from pathlib import Path

from telegram import BotCommand, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

# Ensure project root is on sys.path when executed directly
ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import get_settings
from backend.app.database.connection import db_manager, get_database
from backend.app.database.indexes import ensure_indexes
from telegram_bot.conversations.wizards import build_wizard_handlers
from telegram_bot.handlers.commands import (
    cmd_alerts,
    cmd_compare,
    cmd_fund,
    cmd_funds,
    cmd_help,
    cmd_learn,
    cmd_home,
    cmd_markets,
    cmd_portfolio,
    cmd_price,
    cmd_reports,
    cmd_reset,
    cmd_settings,
    cmd_sips,
    cmd_start,
    cmd_stocks,
    cmd_watchlist,
    handle_callback,
)
from telegram_bot.handlers.advisor import (
    cmd_advisor,
    cmd_find,
    cmd_ideas,
    cmd_plan,
    handle_phase3_callback,
    handle_plan_callback,
)
from telegram_bot.handlers.zerodha import cmd_zerodha, cmd_zlogin, cmd_zsync
from telegram_bot.notifications.dispatcher import deliver_pending_alerts
from telegram_bot.persistence import MongoPersistence

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def post_init(application: Application) -> None:
    db = await db_manager.connect()
    await ensure_indexes(db)
    commands = [
        BotCommand("start", "Initialize bot & main menu"),
        BotCommand("home", "Return to main menu"),
        BotCommand("portfolio", "Portfolio overview & XIRR"),
        BotCommand("stocks", "Stock holdings"),
        BotCommand("funds", "Mutual fund holdings"),
        BotCommand("sips", "SIP overview & schedule"),
        BotCommand("watchlist", "Watched stocks and funds"),
        BotCommand("markets", "Market session status"),
        BotCommand("alerts", "View alert rules"),
        BotCommand("reports", "Generate PDF & CSV reports"),
        BotCommand("add", "Add a transaction"),
        BotCommand("addsip", "Create a SIP schedule"),
        BotCommand("cancel", "Cancel the current wizard"),
        BotCommand("addalert", "Create an alert rule"),
        BotCommand("price", "Quick stock/fund quote & chart"),
        BotCommand("fund", "Is this mutual fund any good? Scorecard"),
        BotCommand("advisor", "SIP advisor: should I raise or trim my SIPs?"),
        BotCommand("plan", "Monthly investment plan: fixed total, market tilts"),
        BotCommand("find", "Find a good fund (ranked shortlists)"),
        BotCommand("ideas", "Stock ideas worth researching"),
        BotCommand("zerodha", "Connect Zerodha (login steps)"),
        BotCommand("zsync", "Import Zerodha holdings, ETFs & funds"),
        BotCommand("compare", "Compare stocks or funds"),
        BotCommand("settings", "Notification preferences"),
        BotCommand("learn", "Investing terms in plain English"),
        BotCommand("help", "What can I do?"),
    ]
    await application.bot.set_my_commands(commands)
    logger.info("Telegram bot initialized and commands registered.")


async def post_shutdown(application: Application) -> None:
    await db_manager.close()


async def poll_pending_alerts_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await deliver_pending_alerts(context.bot, get_database())


async def market_monitor_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Local/long-polling equivalent of the external /cron/market-check call (no-op outside market hours)."""
    from backend.app.alerts.market_monitor import MarketMonitor

    await MarketMonitor(get_database()).run(context.bot)


async def warm_debt_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fill the debt-fund shortlist cache in the background (about 40 seconds, then valid for two days)."""
    from backend.app.services.debt_screener_service import DebtScreenerService

    try:
        await DebtScreenerService(get_database()).screen()
    except Exception as exc:
        logger.info("Debt shortlist warm-up failed: %s", exc)


async def cmd_cancel_idle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Nothing to cancel.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled Telegram bot error: %s", context.error, exc_info=context.error)
    if isinstance(update, Update):
        try:
            if update.callback_query:
                await update.callback_query.answer("⚠️ Something went wrong. Please try again.", show_alert=True)
            elif update.effective_message:
                await update.effective_message.reply_text("⚠️ Something went wrong. Please try again.")
        except Exception:  # never let the error handler itself raise
            pass


def build_telegram_application(token: str, webhook_mode: bool = False) -> Application:
    """Build and wire all Telegram handlers. Shared by polling and Vercel webhook."""
    builder = Application.builder().token(token)
    if webhook_mode:
        # Serverless: every webhook call is a fresh Application, so wizard state must live in MongoDB.
        builder = builder.persistence(MongoPersistence(get_database))
    else:
        builder = builder.post_init(post_init).post_shutdown(post_shutdown)
    app = builder.build()

    for conv in build_wizard_handlers(persistent=webhook_mode):
        app.add_handler(conv)

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("home", cmd_home))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("learn", cmd_learn))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("portfolio", cmd_portfolio))
    app.add_handler(CommandHandler("stocks", cmd_stocks))
    app.add_handler(CommandHandler("funds", cmd_funds))
    app.add_handler(CommandHandler("sips", cmd_sips))
    app.add_handler(CommandHandler("watchlist", cmd_watchlist))
    app.add_handler(CommandHandler("markets", cmd_markets))
    app.add_handler(CommandHandler("alerts", cmd_alerts))
    app.add_handler(CommandHandler("reports", cmd_reports))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("price", cmd_price))
    app.add_handler(CommandHandler("compare", cmd_compare))
    app.add_handler(CommandHandler("fund", cmd_fund))
    app.add_handler(CommandHandler("advisor", cmd_advisor))
    app.add_handler(CommandHandler("plan", cmd_plan))
    app.add_handler(CommandHandler("find", cmd_find))
    app.add_handler(CommandHandler("ideas", cmd_ideas))
    app.add_handler(CommandHandler("zerodha", cmd_zerodha))
    app.add_handler(CommandHandler("zlogin", cmd_zlogin))
    app.add_handler(CommandHandler("zsync", cmd_zsync))
    app.add_handler(CommandHandler("cancel", cmd_cancel_idle))
    app.add_handler(CallbackQueryHandler(handle_phase3_callback, pattern=r"^(adv|find|idea):"))
    app.add_handler(CallbackQueryHandler(handle_plan_callback, pattern=r"^plan:"))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_error_handler(error_handler)
    return app


def main() -> None:
    settings = get_settings()
    token = settings.resolved_telegram_token
    if not token:
        raise RuntimeError(
            "Telegram bot token is missing. Set telegram_api_key or TELEGRAM_BOT_TOKEN in .env"
        )

    app = build_telegram_application(token, webhook_mode=False)
    if app.job_queue:
        app.job_queue.run_repeating(poll_pending_alerts_job, interval=60, first=15)
        app.job_queue.run_repeating(market_monitor_job, interval=600, first=45)
        app.job_queue.run_repeating(warm_debt_job, interval=6 * 3600, first=60)

    logger.info("Starting Telegram bot long polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
