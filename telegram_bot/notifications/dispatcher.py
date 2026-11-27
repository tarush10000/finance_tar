"""Reliable Telegram notification dispatcher with retry and delivery tracking."""

import asyncio
import logging
from typing import Any

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Forbidden, RetryAfter, TelegramError

from backend.app.database.repositories import AlertRepository, BotStateRepository
from backend.app.models.schemas import AlertEvent, DeliveryStatus
from backend.app.services.portfolio_service import PortfolioService

logger = logging.getLogger(__name__)


def alert_inline_keyboard(rule_id: str, instrument_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("View Asset", callback_data=f"asset:view:{instrument_id}"),
                InlineKeyboardButton("View Chart", callback_data=f"chart:price:{instrument_id}:6M"),
            ],
            [
                InlineKeyboardButton("Snooze 24h", callback_data=f"alert:snooze:{rule_id}"),
                InlineKeyboardButton("Disable Rule", callback_data=f"alert:disable:{rule_id}"),
            ],
        ]
    )


async def deliver_pending_alerts(bot: Bot, db: Any, max_retries: int = 3) -> int:
    """Deliver pending/failed alert events with bounded backoff and audit state."""
    alert_repo = AlertRepository(db)
    pending = await alert_repo.list_pending_events()
    delivered = 0

    for event in pending:
        if event.retry_count >= max_retries:
            continue
        rule = await alert_repo.get_rule(event.rule_id)
        chat_id = rule.chat_id if rule and rule.chat_id else None
        if not chat_id:
            await alert_repo.update_event_delivery(
                event.event_id,
                DeliveryStatus.FAILED,
                error_reason="No chat_id associated with rule",
                retry_count=event.retry_count + 1,
            )
            continue

        try:
            msg = await bot.send_message(
                chat_id=chat_id,
                text=event.message,
                reply_markup=alert_inline_keyboard(event.rule_id, event.instrument_id),
            )
            await alert_repo.update_event_delivery(
                event.event_id,
                DeliveryStatus.SENT,
                telegram_message_id=msg.message_id,
                retry_count=event.retry_count,
            )
            delivered += 1
        except RetryAfter as exc:
            await asyncio.sleep(min(int(exc.retry_after) + 1, 10))
            await alert_repo.update_event_delivery(
                event.event_id,
                DeliveryStatus.FAILED,
                error_reason=f"Rate limited: {exc}",
                retry_count=event.retry_count + 1,
            )
        except Forbidden as exc:
            await alert_repo.update_event_delivery(
                event.event_id,
                DeliveryStatus.FAILED,
                error_reason=f"Bot blocked by user: {exc}",
                retry_count=max_retries,
            )
        except TelegramError as exc:
            await alert_repo.update_event_delivery(
                event.event_id,
                DeliveryStatus.FAILED,
                error_reason=str(exc),
                retry_count=event.retry_count + 1,
            )
    return delivered


async def send_daily_summary(bot: Bot, db: Any) -> int:
    """Send daily portfolio summary to all chats with daily_summary_enabled=True."""
    state_repo = BotStateRepository(db)
    chats = await state_repo.list_all()
    if not chats:
        return 0

    summary = await PortfolioService(db).get_portfolio_summary()
    xirr_txt = f"{summary['xirr_pct']}%" if summary.get("xirr_pct") is not None else "N/A"
    text = (
        f"📊 *DAILY PORTFOLIO SUMMARY*\n"
        f"As of: {summary['as_of']} | Status: `{summary['data_status']}`\n\n"
        f"Current value: `₹{summary['current_value']:,.2f}`\n"
        f"Net invested: `₹{summary['net_invested']:,.2f}`\n"
        f"Unrealized P&L: `₹{summary['unrealized_pnl']:+,.2f}` ({summary['return_pct']:+.2f}%)\n"
        f"Portfolio XIRR: `{xirr_txt}`\n"
        f"Day change: `{summary['day_change_pct']:+.2f}%`"
    )

    sent = 0
    for c in chats:
        if not (c.notifications_enabled and c.daily_summary_enabled):
            continue
        try:
            await bot.send_message(chat_id=c.chat_id, text=text, parse_mode="Markdown")
            sent += 1
        except Exception as exc:
            logger.warning("Failed daily summary to %s: %s", c.chat_id, exc)
    return sent
