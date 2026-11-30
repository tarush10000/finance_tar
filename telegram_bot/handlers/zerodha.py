"""Zerodha Kite Connect commands: /zerodha, /zlogin <request_token|redirect URL>, /zsync."""

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from backend.app.data_sources.zerodha_client import (
    ZerodhaClient,
    ZerodhaError,
    ZerodhaNotConfigured,
    ZerodhaSessionExpired,
    extract_request_token,
)
from backend.app.config import get_settings
from backend.app.database.connection import get_database
from backend.app.services.zerodha_sync import ZerodhaSessionRepository, ZerodhaSync
from telegram_bot.handlers.commands import _is_authorized
from telegram_bot.utils import esc

logger = logging.getLogger(__name__)

NOT_CONFIGURED = (
    "Zerodha isn't configured. Create a Kite Connect app at developers.kite.trade, then set "
    "`ZERODHA_API_KEY` and `ZERODHA_API_SECRET` in your environment."
)


async def cmd_zerodha(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    msg = update.effective_message
    try:
        client = ZerodhaClient()
    except ZerodhaNotConfigured:
        await msg.reply_text(NOT_CONFIGURED, parse_mode="Markdown")
        return
    sess = await ZerodhaSessionRepository(get_database()).get()
    status = "no session yet"
    if sess:
        status = f"last login {sess['saved_at']:%d %b %H:%M} UTC (tokens expire daily ~6 AM IST)"
    base = get_settings().backend_base_url.rstrip("/")
    callback = f"{base}/api/v1/zerodha/callback"
    auto = not base.startswith("http://localhost")
    steps = (
        "1. Tap *Log in to Zerodha* below and sign in.\n"
        + (
            "2. You'll land on a page saying *Zerodha connected*, and I'll message you here.\n"
            if auto
            else "2. Copy the *whole URL* you're redirected to and send `/zlogin <url>`.\n"
        )
        + "3. Send /zsync to import your stocks, ETFs and mutual funds.\n\n"
        + f"Kite app Redirect URL should be: `{callback}`"
    )
    await msg.reply_text(
        f"🪁 *Zerodha*\nStatus: {status}\n\n{steps}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔑 Log in to Zerodha", url=client.login_url)]]),
    )


async def cmd_zlogin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: `/zlogin <redirect URL or request_token>` (see /zerodha)", parse_mode="Markdown")
        return
    try:
        client = ZerodhaClient()
        token = extract_request_token(" ".join(context.args))
        data = await client.exchange_request_token(token)
    except ZerodhaNotConfigured:
        await update.message.reply_text(NOT_CONFIGURED, parse_mode="Markdown")
        return
    except ZerodhaError as exc:
        await update.message.reply_text(f"❌ Zerodha login failed: {exc}\nTokens are single-use; log in again via /zerodha.")
        return
    finally:
        try:  # don't leave the token sitting in the chat
            await update.message.delete()
        except Exception:
            pass
    await ZerodhaSessionRepository(get_database()).save(data["access_token"], data.get("user_name", ""))
    await update.effective_chat.send_message(
        f"✅ Logged in as *{esc(data.get('user_name', 'Zerodha user'))}*. Run /zsync to import your holdings.",
        parse_mode="Markdown",
    )


async def cmd_zsync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    db = get_database()
    msg = update.effective_message  # works for both /zsync and the "Sync Zerodha" button
    try:
        client = ZerodhaClient()
    except ZerodhaNotConfigured:
        await msg.reply_text(NOT_CONFIGURED, parse_mode="Markdown")
        return
    sess = await ZerodhaSessionRepository(db).get()
    if not sess:
        await msg.reply_text("Not logged in to Zerodha. Use /zerodha first.")
        return
    client.access_token = sess["access_token"]
    await msg.reply_text("⏳ Syncing from Zerodha…")
    try:
        report = await ZerodhaSync(db, client).sync()
    except ZerodhaSessionExpired:
        await msg.reply_text("🔒 Zerodha session expired (tokens last one day). Log in again with /zerodha.")
        return
    except ZerodhaError as exc:
        await msg.reply_text(f"❌ Zerodha error: {exc}")
        return
    lines = ["✅ *Zerodha sync complete*",
             f"Stocks/ETFs checked: `{report['etf_or_equity_count']}` | Already in sync: `{report['unchanged']}`"]
    if report["equity"]:
        lines.append("Stocks/ETFs updated: " + ", ".join(esc(x) for x in report["equity"][:20]))
    if report["mf"]:
        lines.append("Funds updated: " + ", ".join(esc(x) for x in report["mf"][:20]))
    if report.get("sips"):
        lines.append("SIPs updated: " + ", ".join(esc(x) for x in report["sips"][:20]))
    if report.get("removed"):
        lines.append("Removed stale positions: " + ", ".join(esc(x) for x in report["removed"]))
    if report["unmatched"]:
        lines.append("⚠️ Not imported: " + "; ".join(esc(x) for x in report["unmatched"][:10]))
    if report.get("watching"):
        lines.append(f"👀 Now watching `{report['watching']}` new holding(s) automatically.")
    lines.append("Use /portfolio to review.")
    await msg.reply_text("\n".join(lines), parse_mode="Markdown")
