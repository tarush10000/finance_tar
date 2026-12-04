"""Phase 3 Telegram features: /advisor (SIP suggestions), /find (fund shortlists), /ideas (stock research list)."""

import logging
from typing import Any, Dict, List, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from backend.app.analysis.fund_screener import SCREENS
from backend.app.analysis.plan import BUCKETS, DEFAULT_PLAN, clean_plan, plan_total
from backend.app.analysis.sip_advisor import valuation_effect
from backend.app.database.connection import get_database
from backend.app.database.repositories import BotStateRepository
from backend.app.services.advisor_service import AdvisorService
from backend.app.services.instrument_resolver import InstrumentResolver
from backend.app.services.screener_service import ScreenerService
from backend.app.services.stock_ideas_service import StockIdeasService
from telegram_bot.handlers.commands import _asset_detail_text, _detail_keyboard, _edit, _is_authorized
from telegram_bot.utils import esc

logger = logging.getLogger(__name__)

FLEX_CHOICES = (0, 25, 50, 75)
GOLD_CHOICES = (5, 10, 15, 20)
ACTION_ICON = {"increase": "🟢", "decrease": "🟠", "keep": "⚪"}
HOME = [InlineKeyboardButton("🏠 Home", callback_data="nav:home")]


def display_name(name: str, limit: int = 40) -> str:
    """'Parag Parikh Flexi Cap Fund - Direct Plan - Growth' -> 'Parag Parikh Flexi Cap Fund'."""
    parts = name.replace(chr(0x2013), "-").split(" - ")
    keep = []
    for part in parts:
        if part.strip().lower().startswith(("direct", "regular")):
            break
        keep.append(part)
    short = " - ".join(keep).strip() or name
    return short if len(short) <= limit else short[: limit - 1].rstrip() + chr(0x2026)



def inr(x: float) -> str:
    return f"₹{x:,.0f}"


def ordinal(n: float) -> str:
    n = int(round(n))
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


# ----------------------------------------------------------------------------- advisor


def format_advice(data: Dict[str, Any]) -> str:
    flex = data["flex_pct"]
    lines = ["🧭 *SIP Advisor*"]
    lines.append(
        f"_Gentle tilts around your normal amounts (within ±{flex}%). I never suggest stopping a SIP._"
        if flex else "_Suggestions are switched off (⚙️ Limits to turn them on)._"
    )
    snaps = data["valuation"]
    if snaps:
        lines += ["", "*Is the market cheap or dear?*"]
        for key in ("nifty50", "nifty500", "midcap150", "smallcap250"):
            s = snaps.get(key)
            if not s:
                continue
            if s["percentile"] is None:
                lines.append(f"• {s['label']}: P/E {s['pe']:.1f} (history still building)")
                continue
            _, label = valuation_effect(s["percentile"])
            lines.append(f"• {s['label']}: P/E {s['pe']:.1f}, {label} ({ordinal(s['percentile'])} percentile, vs {s['samples'] // 12}y of history)")
    if not data["sips"]:
        lines += ["", "No SIPs found yet. Use /zsync to import them from Zerodha, or /addsip."]
    else:
        lines += ["", "*Your SIPs*"]
    for it in data["sips"]:
        icon = ACTION_ICON[it["action"]]
        head = f"{icon} *{esc(display_name(it['name']))}*"
        if it["action"] == "keep":
            lines.append(f"{head}\n   Keep {inr(it['current'])}")
        else:
            lines.append(
                f"{head}\n   {inr(it['current'])} → *{inr(it['suggested'])}* ({it['change_pct']:+.0f}%), "
                f"normal is {inr(it['base'])}"
            )
        for sig in it["signals"]:
            lines.append(f"   • {esc(sig['text'])}")
        if it.get("note"):
            lines.append(f"   ⚠️ {esc(it['note'])}")
        if it["current"] != it["base"] and it["status"] == "ACTIVE" and it["action"] == "keep":
            lines.append(f"   _Your normal amount is {inr(it['base'])}; tap below if {inr(it['current'])} is your new normal._")
        if it["quality"] and it["quality"] != "Strong" and it["quality"] != "Good":
            lines.append(f"   🏅 Fund rating: {esc(it['quality'])}. Check it below.")
        elif not it["quality_known"] and it["class"] == "equity":
            lines.append("   🏅 Not rated yet: tap Check to see how good the fund is.")
    active = [it for it in data["sips"] if it["status"] == "ACTIVE"]
    now_total, new_total = sum(it["current"] for it in active), sum(it["suggested"] for it in active)
    if active and abs(new_total - now_total) >= 1:
        lines += ["", f"*Monthly total:* {inr(now_total)} → {inr(new_total)} ({new_total - now_total:+,.0f}). "
                      "Only act if you're comfortable with the new total."]
    mix = data["weights"]
    if sum(data["values"].values()) > 0:
        lines += ["", f"*Your mix:* Equity {mix['equity']:.0f}% · Gold {mix['gold']:.0f}% (target {data['gold_target']:g}%) · Other {mix['other']:.0f}%"]
        if data.get("mix_note"):
            lines.append(f"💡 {esc(data['mix_note'])}")
    lines += ["", "_A tilt, not a prediction: markets can stay cheap or dear for years. Only change a SIP if it fits your budget. "
                  "Tracking aid, not financial advice._"]
    return "\n".join(lines)


def advice_keyboard(data: Dict[str, Any]) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for it in data["sips"]:
        label = display_name(it["name"], 16)
        row = [InlineKeyboardButton(f"🏅 Check {label}", callback_data=f"fund:score:{it['instrument_id']}")]
        if it["current"] != it["base"] and it["status"] == "ACTIVE":
            row.append(InlineKeyboardButton(f"📌 {inr(it['current'])} is my normal", callback_data=f"adv:base:{it['sip_id']}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("📋 My monthly plan", callback_data="plan:open")])
    rows.append([
        InlineKeyboardButton("⚙️ Limits", callback_data="adv:settings"),
        InlineKeyboardButton("🔄 Refresh", callback_data="adv:open"),
    ])
    rows.append(HOME)
    return InlineKeyboardMarkup(rows)


async def _advice_view(chat_id: int) -> tuple:
    data = await AdvisorService(get_database()).advise(chat_id)
    return format_advice(data), advice_keyboard(data)


async def cmd_advisor(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    msg = update.effective_message
    wait = await msg.reply_text("⏳ Reading the market…")
    try:
        text, kb = await _advice_view(update.effective_chat.id)
    except Exception as exc:
        logger.warning("Advisor failed: %s", exc, exc_info=True)
        await wait.edit_text("Couldn't build the advice right now (a data source is unavailable). Try again in a bit.")
        return
    await wait.edit_text(text, reply_markup=kb, parse_mode="Markdown")


# ----------------------------------------------------------------------------- monthly plan


def _plan_lines(plan: Dict[str, float]) -> List[str]:
    return [f"• {label}: {inr(plan[key])}" for key, label in BUCKETS.items() if plan.get(key, 0) > 0]


def plan_intro_view() -> tuple:
    """Shown the first time: set your own plan or just use the default."""
    text = (
        "📋 *Monthly plan*\n"
        "Tell me how much you want to put away each month and where (large cap, flexi cap, smallcap, debt, gold). "
        "Each month I'll suggest small tilts based on how cheap or dear the market is, but your *total stays fixed*: "
        "the debt part absorbs any change.\n\n"
        f"*Default plan ({inr(plan_total(DEFAULT_PLAN))} a month)*\n" + "\n".join(_plan_lines(DEFAULT_PLAN)) +
        "\n\n_You can edit any amount later._"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Enter my own amounts", callback_data="plan:enter")],
        [InlineKeyboardButton("⏭ Use the default plan", callback_data="plan:default")],
        HOME,
    ])
    return text, kb


def plan_menu_view(plan: Dict[str, float], note: str = "") -> tuple:
    plan = clean_plan(plan)
    text = (note + "\n\n" if note else "") + f"📋 *Your plan: {inr(plan_total(plan))} a month*\n" + "\n".join(
        f"• {label}: {inr(plan[key])}" for key, label in BUCKETS.items()
    ) + "\n\n_Tap a part to change it. The total is just the sum of the parts._"
    rows = [
        [InlineKeyboardButton(f"✏️ {label} {inr(plan[key])}", callback_data=f"plan:edit:{key}")]
        for key, label in BUCKETS.items()
    ]
    rows += [
        [InlineKeyboardButton("🔁 Re-enter all", callback_data="plan:enter"),
         InlineKeyboardButton("↩️ Reset to default", callback_data="plan:default")],
        [InlineKeyboardButton("📊 This month's split", callback_data="plan:open")],
        HOME,
    ]
    return text, InlineKeyboardMarkup(rows)


def gap_line(running: float, target: float) -> str:
    """How what you actually run in SIPs compares with this month's suggested amount for the part."""
    if running <= 0:
        return "⚠️ No SIP yet."
    diff = target - running
    if abs(diff) < max(0.1 * target, 1):
        return f"You run {inr(running)}: on track."
    if diff > 0:
        return f"You run {inr(running)}: {inr(diff)} short."
    return f"You run {inr(running)}: {inr(-diff)} above."


# plan part -> (/find shortlist to open, button label)
FIND_BUTTON = {
    "large": ("nifty50", "Nifty 50 funds"), "flexi": ("flexi", "Flexi cap funds"), "mid": ("mid", "Midcap funds"),
    "small": ("small", "Smallcap funds"), "gold": ("gold", "Gold ETFs"), "debt": ("debt", "Debt funds"),
}


def needs_fund(b: Dict[str, Any]) -> bool:
    """True when what you run in this part is clearly below this month's amount."""
    return b["running"] < 0.9 * b["suggested"]


def format_plan(data: Dict[str, Any]) -> str:
    total = data["total"]
    lines = [f"📋 *Your plan: {inr(total)} a month*",
             "_The total stays fixed. Small tilts for the market; debt absorbs the difference._"]
    for b in data["buckets"]:
        diff = b["suggested"] - b["plan"]
        icon = "🟢" if diff > 0 else "🟠" if diff < 0 else "⚪"
        head = (f"{icon} *{esc(b['label'])}*: keep {inr(b['plan'])}" if diff == 0 else
                f"{icon} *{esc(b['label'])}*: {inr(b['plan'])} → *{inr(b['suggested'])}*")
        lines += ["", head, esc(b["why"]), gap_line(b["running"], b["suggested"])]
    short = total - data["running_total"]
    if data["running_total"] > 0:
        lines += ["", f"*Your SIPs today:* {inr(data['running_total'])} of {inr(total)}"
                      + (f" ({inr(short)} short)" if short >= 1 else "")]
    elif not data.get("has_holdings"):
        lines += ["", "_No SIPs found yet: /zsync imports them from Zerodha, or use /addsip._"]
    lines += ["", "_A guide, not advice. Markets can stay cheap or dear for years._"]
    return "\n".join(lines)


def plan_keyboard(data: Optional[Dict[str, Any]] = None) -> InlineKeyboardMarkup:
    finds = [InlineKeyboardButton(f"🔎 {FIND_BUTTON[b['key']][1]}", callback_data=f"find:run:{FIND_BUTTON[b['key']][0]}")
             for b in (data or {}).get("buckets", []) if needs_fund(b) and FIND_BUTTON[b["key"]][0] in SCREENS]
    return InlineKeyboardMarkup([finds[i:i + 2] for i in range(0, len(finds), 2)] + [
        [InlineKeyboardButton("✏️ Edit plan", callback_data="plan:menu"),
         InlineKeyboardButton("🔄 Refresh", callback_data="plan:open")],
        [InlineKeyboardButton("🧭 Per-SIP advice", callback_data="adv:open")],
        HOME,
    ])


async def _plan_view(chat_id: int) -> tuple:
    data = await AdvisorService(get_database()).advise_plan(chat_id)
    if data["plan"] is None:
        return plan_intro_view()
    return format_plan(data), plan_keyboard(data)


async def save_plan(chat_id: int, plan: Dict[str, float]) -> Dict[str, float]:
    repo = BotStateRepository(get_database())
    s = await repo.get_or_create(chat_id)
    s.plan = clean_plan(plan)
    await repo.upsert(s)
    return s.plan


async def cmd_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    msg = update.effective_message
    wait = await msg.reply_text("⏳ Reading the market…")
    try:
        text, kb = await _plan_view(update.effective_chat.id)
    except Exception as exc:
        logger.warning("Plan failed: %s", exc, exc_info=True)
        await wait.edit_text("Couldn't build the plan right now (a data source is unavailable). Try again in a bit.")
        return
    await wait.edit_text(text, reply_markup=kb, parse_mode="Markdown")


async def handle_plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """plan:open | plan:menu | plan:default | plan:defaultyes (plan:enter and plan:edit:<bucket> open the wizard)."""
    if not _is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    action = (query.data or "").split(":", 1)[1]
    chat_id = update.effective_chat.id
    repo = BotStateRepository(get_database())

    if action == "open":
        await _edit(query, "⏳ Reading the market…")
        try:
            text, kb = await _plan_view(chat_id)
        except Exception as exc:
            logger.warning("Plan failed: %s", exc, exc_info=True)
            await _edit(query, "Couldn't build the plan right now (a data source is unavailable). Try again in a bit.",
                        reply_markup=InlineKeyboardMarkup([HOME]))
            return
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif action == "menu":
        s = await repo.get_or_create(chat_id)
        text, kb = plan_menu_view(s.plan or DEFAULT_PLAN)
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif action == "default":
        s = await repo.get_or_create(chat_id)
        if s.plan:  # don't silently overwrite a plan the user typed in
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("Yes, reset to default", callback_data="plan:defaultyes")],
                                       [InlineKeyboardButton("No, keep mine", callback_data="plan:menu")]])
            await _edit(query, f"Replace your plan ({inr(plan_total(clean_plan(s.plan)))} a month) with the default "
                               f"({inr(plan_total(DEFAULT_PLAN))})?", reply_markup=kb)
            return
        plan = await save_plan(chat_id, DEFAULT_PLAN)
        text, kb = plan_menu_view(plan, "✅ Using the default plan. Change any amount you like.")
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif action == "defaultyes":
        plan = await save_plan(chat_id, DEFAULT_PLAN)
        text, kb = plan_menu_view(plan, "✅ Reset to the default plan.")
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")


async def _advisor_settings_view(chat_id: int) -> tuple:
    s = await BotStateRepository(get_database()).get_or_create(chat_id)
    text = (
        "⚙️ *Advisor limits*\n\n"
        f"*How far from your normal amount may I suggest?* Now: "
        + ("`off`" if s.sip_flex_pct == 0 else f"`±{s.sip_flex_pct}%`")
        + f"\n*Gold target:* `{s.gold_target_pct:g}%` of your portfolio\n\n"
        "_The advisor tilts SIPs around the amount you treat as normal. It moves in small steps and ignores changes under 10%._"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(("● " if s.sip_flex_pct == f else "") + ("Off" if f == 0 else f"±{f}%"), callback_data=f"adv:flex:{f}")
         for f in FLEX_CHOICES],
        [InlineKeyboardButton(("● " if abs(s.gold_target_pct - g) < 0.01 else "") + f"Gold {g}%", callback_data=f"adv:gold:{g}")
         for g in GOLD_CHOICES],
        [InlineKeyboardButton("⬅️ Back to advisor", callback_data="adv:open")],
    ])
    return text, kb


# ----------------------------------------------------------------------------- fund finder


FIND_ROWS = (("large", "flexi"), ("mid", "small"), ("elss", "nifty50"), ("next50", "gold"), ("debt",))


def find_menu() -> tuple:
    text = (
        "🔎 *Find a good fund*\n"
        "Pick a type. I'll rank the funds in it using AMFI's official numbers: how often each beat its own benchmark over 3, 5 "
        "and 10 years, how steady that edge was, and its size. For index funds and gold the gap to the index (cost) decides.\n\n"
        "_Not sure? A Nifty 50 index fund plus a flexi cap fund is a classic simple start._"
    )
    rows = [[InlineKeyboardButton(SCREENS[k]["title"], callback_data=f"find:run:{k}") for k in row] for row in FIND_ROWS]
    rows.append(HOME)
    return text, InlineKeyboardMarkup(rows)


def format_debt(res: Dict[str, Any]) -> str:
    lines = ["🔎 *Debt funds*",
             "_Bigger fund houses only. Ranked by 3-year return among funds that never had a bad fall._"]
    if res.get("empty"):
        return "\n".join(lines + ["", "No fund passed the checks right now. Try again later."])
    for kind in res["kinds"]:
        if not kind["picks"]:
            continue
        lines += ["", f"*{esc(kind['title'])}*: {esc(kind['blurb'])}"]
        for i, p in enumerate(kind["picks"], 1):
            one = f" · 1Y {p['cagr1']:.1f}%" if p.get("cagr1") is not None else ""
            lines += ["", f"{i}. *{esc(display_name(p['name'], 38))}*", f"   3Y {p['cagr3']:.1f}% a year{one}"]
    lines += ["", "_Look at the fund's size and cost before investing. Past returns don't guarantee future ones._"]
    return "\n".join(lines)


def format_screen(res: Dict[str, Any]) -> str:
    lines = [f"🔎 *{esc(res['title'])}*"]
    if res.get("empty") or not res["eligible"]:
        return "\n".join(lines + ["", "No funds met the basic filters (size and track record) right now."])
    if res["mode"] == "active":
        lines.append(
            f"_{res['beat_5y']} of {res['eligible']} funds (size ≥ ₹{res['min_aum']:,.0f} cr, 5+ years old) beat their benchmark over 5 years._"
        )
    else:
        lines.append(
            f"_{res['eligible']} qualifying options. The best and worst differ by only {res['spread']:.2f}% a year, "
            "so choose a Direct plan from a large fund house and don't agonise._"
        )
    if res.get("stale_since"):
        lines.append(f"_⚠️ AMFI's site isn't responding, so these figures are from {res['stale_since']}._")
    lines.append("")
    for i, p in enumerate(res["picks"], 1):
        held = " ✅ _you hold this_" if p.get("held") else ""
        g = p["gaps"]
        parts = [f"5Y {p['r5']:.1f}%" + (f" ({g['5Y']:+.1f} vs index)" if g["5Y"] is not None else "")]
        if p.get("r3") is not None:
            parts.append(f"3Y {p['r3']:.1f}%")
        if p.get("r10") is not None:
            parts.append(f"10Y {p['r10']:.1f}%")
        lines.append(f"{i}. *{esc(p['name'])}*{held}\n   {' · '.join(parts)} · size ₹{p['aum']:,.0f} cr\n   _{esc(p['summary'])}_")
    lines += ["", "_Past returns don't guarantee future ones. A shortlist to research, not advice. "
                  "Tap Check for cost, risk and consistency in detail._"]
    return "\n".join(lines)


def screen_keyboard(res: Dict[str, Any]) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if res["key"] != "gold":  # gold ETFs are bought on the exchange, the scorecard is for mutual funds
        for i, p in enumerate(res["picks"]):
            rows.append([InlineKeyboardButton(f"🏅 Check #{i + 1}: {p['name'][:30]}", callback_data=f"find:chk:{res['key']}:{i}")])
    rows.append([InlineKeyboardButton("⬅️ Other types", callback_data="find:menu")])
    rows.append(HOME)
    return InlineKeyboardMarkup(rows)


async def cmd_find(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    text, kb = find_menu()
    await update.effective_message.reply_text(text, reply_markup=kb, parse_mode="Markdown")


# ----------------------------------------------------------------------------- stock ideas


def format_ideas(res: Dict[str, Any]) -> str:
    lines = ["💡 *Stock ideas worth researching*",
             "_Nifty 100 companies that pass at least 4 of 5 health checks (returns on equity, margins, profit growth, price, debt)._"]
    if res["analysed"] < res["universe"]:
        lines.append(f"_Analysed {res['analysed']} of {res['universe']} so far; the list improves each night._")
    if not res["picks"]:
        return "\n".join(lines + ["", "Nothing to show yet. Tap *Analyse more* to build the list."])
    lines.append("")
    for i, p in enumerate(res["picks"], 1):
        bits = []
        if p["roe"] is not None:
            bits.append(f"ROE {p['roe'] * 100:.0f}%")
        if p["pe"] is not None:
            bits.append(f"P/E {p['pe']:.0f}")
        if p["pullback_pct"] is not None:
            bits.append(f"{p['pullback_pct']:.0f}% below 52-week high")
        lines.append(f"{i}. *{esc(p['symbol'])}* — {esc(display_name(p['name'] or '', 30))} ({p['passed']}/{p['known']} checks)\n   {' · '.join(bits)}")
    lines += ["", "_A research list, not buy calls: a healthy business can still be a poor buy at the wrong price. Data from Yahoo Finance and sometimes stale._"]
    return "\n".join(lines)


def ideas_keyboard(res: Dict[str, Any]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"{p['symbol']}", callback_data=f"idea:open:{p['symbol']}") for p in res["picks"][i:i + 3]]
            for i in range(0, len(res["picks"]), 3)]
    if res["analysed"] < res["universe"]:
        rows.append([InlineKeyboardButton("🔄 Analyse 20 more", callback_data="idea:more")])
    rows.append(HOME)
    return InlineKeyboardMarkup(rows)


async def cmd_ideas(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    res = await StockIdeasService(get_database()).ideas()
    await update.effective_message.reply_text(format_ideas(res), reply_markup=ideas_keyboard(res), parse_mode="Markdown")


# ----------------------------------------------------------------------------- callbacks


async def handle_phase3_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    db = get_database()
    chat_id = update.effective_chat.id

    if data == "adv:open":
        await _edit(query, "⏳ Reading the market…")
        try:
            text, kb = await _advice_view(chat_id)
        except Exception as exc:
            logger.warning("Advisor failed: %s", exc, exc_info=True)
            await _edit(query, "Couldn't build the advice right now (a data source is unavailable). Try again in a bit.")
            return
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif data == "adv:settings":
        text, kb = await _advisor_settings_view(chat_id)
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif data.startswith(("adv:flex:", "adv:gold:")):
        repo = BotStateRepository(db)
        s = await repo.get_or_create(chat_id)
        _, kind, val = data.split(":")
        if kind == "flex" and int(val) in FLEX_CHOICES:
            s.sip_flex_pct = int(val)
        elif kind == "gold" and int(val) in GOLD_CHOICES:
            s.gold_target_pct = float(val)
        await repo.upsert(s)
        text, kb = await _advisor_settings_view(chat_id)
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif data.startswith("adv:base:"):
        sip = await AdvisorService(db).set_base_to_current(data.split(":", 2)[2])
        await query.message.reply_text(
            f"📌 Done. {inr(float(sip.amount))} is now the normal amount for {sip.scheme_name[:40]}." if sip else "SIP not found."
        )
    elif data == "find:menu":
        text, kb = find_menu()
        await _edit(query, text, reply_markup=kb, parse_mode="Markdown")
    elif data.startswith("find:run:"):
        key = data.split(":", 2)[2]
        if key not in SCREENS:
            return
        await _edit(query, "⏳ Ranking debt funds (this can take up to a minute)…" if key == "debt" else "⏳ Ranking funds…")
        if key == "debt":
            from backend.app.services.debt_screener_service import DebtPending, DebtScreenerService

            try:
                res = await DebtScreenerService(db).screen()
            except DebtPending as pending:
                again = InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Check again", callback_data="find:run:debt")],
                                              [InlineKeyboardButton("⬅️ Other types", callback_data="find:menu")], HOME])
                got = f" ({pending.done} of {pending.total} funds checked)" if pending.total else ""
                await _edit(query, f"⏳ Still gathering the debt fund data{got}. Tap *Check again* in a minute.",
                            reply_markup=again, parse_mode="Markdown")
                return
            except Exception as exc:
                logger.warning("Debt screener failed: %s", exc, exc_info=True)
                await _edit(query, "Couldn't load debt funds right now. Try again in a minute.",
                            reply_markup=InlineKeyboardMarkup([HOME]))
                return
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Other types", callback_data="find:menu")], HOME])
            await _edit(query, format_debt(res), reply_markup=kb, parse_mode="Markdown")
            return
        try:
            res = await ScreenerService(db).screen(key)
        except Exception as exc:
            logger.warning("Screener failed: %s", exc, exc_info=True)
            await _edit(query, "AMFI's data site is down right now and I have no saved copy of this list yet. Try again later, or pick another type.", reply_markup=InlineKeyboardMarkup([HOME]))
            return
        await _edit(query, format_screen(res), reply_markup=screen_keyboard(res), parse_mode="Markdown")
    elif data.startswith("find:chk:"):
        from telegram_bot.handlers.commands import _send_scorecard

        _, _, key, idx = data.split(":")
        try:
            res = await ScreenerService(db).screen(key)
        except Exception as exc:
            logger.warning("Screener failed: %s", exc, exc_info=True)
            await query.message.reply_text("AMFI's data site is down right now. Try again later.")
            return
        try:
            name = res["picks"][int(idx)]["name"]
        except (IndexError, ValueError):
            await query.message.reply_text("That list changed; open it again from /find.")
            return
        inst = await InstrumentResolver(db).resolve_fund_by_name(name)
        if not inst:
            await query.message.reply_text(f"Couldn't match {name} to a fund on MFapi.")
            return
        await _send_scorecard(query.message, inst)
    elif data == "idea:more":
        svc = StockIdeasService(db)
        await _edit(query, "⏳ Analysing 20 more companies (about 20 seconds)…")
        await svc.refresh_chunk(max_stocks=20, budget_seconds=35)
        res = await svc.ideas()
        await _edit(query, format_ideas(res), reply_markup=ideas_keyboard(res), parse_mode="Markdown")
    elif data == "idea:menu":
        res = await StockIdeasService(db).ideas()
        await _edit(query, format_ideas(res), reply_markup=ideas_keyboard(res), parse_mode="Markdown")
    elif data.startswith("idea:open:"):
        inst = await InstrumentResolver(db).ensure_stock(data.split(":", 2)[2])
        if not inst:
            await query.message.reply_text("Couldn't load that stock right now.")
            return
        await query.message.reply_text(
            await _asset_detail_text(inst), reply_markup=await _detail_keyboard(db, inst), parse_mode="Markdown"
        )


# ----------------------------------------------------------------------------- monthly review (sent by the nightly job)


def format_review(items: List[Dict[str, Any]]) -> str:
    lines = ["🗓 *SIP check-in*", "_Instalments due in the next few days:_", ""]
    for it in items:
        when = it["next_date"]
        if it["action"] == "keep":
            lines.append(f"⚪ *{esc(display_name(it['name']))}*: keep {inr(it['current'])} (due {when})")
        else:
            why = it["signals"][0]["text"] if it["signals"] else ""
            lines.append(f"{ACTION_ICON[it['action']]} *{esc(display_name(it['name']))}*: {inr(it['current'])} → *{inr(it['suggested'])}* "
                         f"({it['change_pct']:+.0f}%), due {when}\n   _{esc(why)}_")
    lines += ["", "_Only change a SIP if it fits your budget. Tap below for the full picture._"]
    return "\n".join(lines)


async def send_sip_review(bot: Any, db: Any) -> int:
    """Called by the nightly job: message each chat about SIPs due in the next few days (once per instalment)."""
    adv = AdvisorService(db)
    due = await adv.due_for_review()
    if not due:
        return 0
    due_ids = {s.sip_id for s in due}
    sent = 0
    for chat in await BotStateRepository(db).list_all():
        if not chat.notifications_enabled:
            continue
        try:
            data = await adv.advise(chat.chat_id)
            items = [it for it in data["sips"] if it["sip_id"] in due_ids]
            if not items:
                continue
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🧭 Open SIP advisor", callback_data="adv:open")]])
            await bot.send_message(chat_id=chat.chat_id, text=format_review(items), parse_mode="Markdown", reply_markup=kb)
            sent += 1
        except Exception as exc:
            logger.warning("SIP review failed for %s: %s", chat.chat_id, exc)
    if sent:
        for sip in due:
            await adv.mark_reviewed(sip)
    return sent
