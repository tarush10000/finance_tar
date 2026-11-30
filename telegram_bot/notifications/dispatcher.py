"""Reliable Telegram notification dispatcher with retry and delivery tracking."""

import asyncio
import logging
from datetime import date, timedelta
from typing import Any, List, Optional, Tuple

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Forbidden, RetryAfter, TelegramError

from backend.app.database.repositories import (
    AlertRepository,
    BotStateRepository,
    InstrumentRepository,
    NavRepository,
    PriceRepository,
    SnapshotRepository,
)
from backend.app.models.schemas import AlertEvent, DeliveryStatus, InstrumentType
from backend.app.services.portfolio_service import PortfolioService
from backend.app.utils.market_calendar import today_ist
from telegram_bot.utils import esc as escape_md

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


async def _week_return_pct(db: Any, inst: Any, today: date) -> Optional[float]:
    """% change over the last ~7 days from cached prices / NAVs."""
    start = (today - timedelta(days=14)).isoformat()
    if inst.type == InstrumentType.STOCK:
        pairs = [(p.date, p.close) for p in await PriceRepository(db).get_series(inst.id, start)]
    else:
        pairs = [(n.date, n.nav) for n in await NavRepository(db).get_series(inst.id, start)]
    if len(pairs) < 2:
        return None
    cutoff = (today - timedelta(days=7)).isoformat()
    base = [v for d, v in pairs if d <= cutoff]
    ref = base[-1] if base else pairs[0][1]
    if ref <= 0:
        return None
    return (pairs[-1][1] - ref) / ref * 100.0


async def build_weekly_digest(db: Any, today: Optional[date] = None) -> str:
    today = today or today_ist()
    summary = await PortfolioService(db).get_portfolio_summary()
    if summary["current_value"] <= 0:
        return "📅 *Weekly digest*\n\nNothing to report yet. Import your holdings with /zsync."

    lines = ["📅 *Your week in investing*", ""]
    snaps = await SnapshotRepository(db).list_all()
    cutoff = (today - timedelta(days=7)).isoformat()
    older = [s for s in snaps if s.date <= cutoff]
    if older:
        prev = older[-1]
        # market movement only: strip out money you added during the week
        added = summary["net_invested"] - prev.total_invested
        move = summary["current_value"] - prev.current_value - added
        pct = move / prev.current_value * 100.0 if prev.current_value > 0 else 0.0
        sign = "+" if move >= 0 else "-"
        lines.append(f"{'🟢' if move >= 0 else '🔴'} This week: `{sign}₹{abs(move):,.0f}` (`{pct:+.2f}%`) from market moves")
    lines.append(f"💰 Worth `₹{summary['current_value']:,.0f}` · overall `{summary['return_pct']:+.1f}%` on `₹{summary['net_invested']:,.0f}` invested")
    if summary.get("xirr_pct") is not None:
        lines.append(f"📈 Yearly growth rate (XIRR): `{summary['xirr_pct']}%`")

    inst_repo = InstrumentRepository(db)
    movers: List[Tuple[str, float]] = []
    for h in summary["holdings"]:
        inst = await inst_repo.get_by_id(h["instrument_id"])
        if not inst:
            continue
        wk = await _week_return_pct(db, inst, today)
        if wk is not None:
            movers.append((h["symbol"] if inst.type == InstrumentType.STOCK else h["name"][:28], wk))
    if movers:
        movers.sort(key=lambda x: x[1], reverse=True)
        best = [f"▲ {escape_md(n)} `{v:+.1f}%`" for n, v in movers[:3] if v > 0]
        worst = [f"▼ {escape_md(n)} `{v:+.1f}%`" for n, v in movers[::-1][:3] if v < 0]
        if best:
            lines += ["", "*Best this week*"] + best
        if worst:
            lines += ["", "*Weakest this week*"] + worst

    review = [h for h in summary["holdings"] if h["return_pct"] <= -10]
    if review:
        lines += ["", "🔎 *Worth a look* (down 10%+ from what you paid)"]
        lines += [f"• {escape_md(h['name'][:32])} `{h['return_pct']:+.1f}%`" for h in review[:5]]
        lines.append("_Down isn't automatically bad for a long-term holding. Check /sips and the fund's chart before acting._")
    lines += ["", "_Tracking aid only, not financial advice._"]
    return "\n".join(lines)


async def send_weekly_digest(bot: Bot, db: Any) -> int:
    text = await build_weekly_digest(db)
    sent = 0
    for c in await BotStateRepository(db).list_all():
        if not c.notifications_enabled:
            continue
        try:
            await bot.send_message(chat_id=c.chat_id, text=text, parse_mode="Markdown")
            sent += 1
        except Exception as exc:
            logger.warning("Failed weekly digest to %s: %s", c.chat_id, exc)
    return sent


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
