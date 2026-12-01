"""Inline keyboards for Telegram bot navigation."""

from typing import List

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from backend.app.models.schemas import Instrument


def home_menu_keyboard() -> InlineKeyboardMarkup:
    """Six buttons. Everything occasional lives under 'More'."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 Portfolio", callback_data="nav:portfolio"),
                InlineKeyboardButton("🔄 SIPs", callback_data="nav:sips"),
            ],
            [
                InlineKeyboardButton("🔎 Look up a fund/stock", callback_data="menu:price"),
                InlineKeyboardButton("👀 Watchlist", callback_data="nav:watchlist"),
            ],
            [
                InlineKeyboardButton("🪁 Sync Zerodha", callback_data="menu:zsync"),
                InlineKeyboardButton("⋯ More", callback_data="menu:more"),
            ],
        ]
    )


def more_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🧭 SIP advisor", callback_data="adv:open"),
                InlineKeyboardButton("📋 Monthly plan", callback_data="plan:open"),
            ],
            [
                InlineKeyboardButton("🔎 Find a fund", callback_data="find:menu"),
                InlineKeyboardButton("💡 Stock ideas", callback_data="idea:menu"),
            ],
            [
                InlineKeyboardButton("➕ Add investment", callback_data="menu:add"),
            ],
            [
                InlineKeyboardButton("🏦 Mutual funds", callback_data="nav:funds:0"),
                InlineKeyboardButton("📈 Stocks & ETFs", callback_data="nav:stocks:0"),
            ],
            [
                InlineKeyboardButton("🔔 My alerts", callback_data="nav:alerts"),
                InlineKeyboardButton("📄 Reports", callback_data="nav:reports"),
            ],
            [
                InlineKeyboardButton("📚 Learn", callback_data="learn:menu"),
                InlineKeyboardButton("⚙️ Settings", callback_data="nav:settings"),
            ],
            [InlineKeyboardButton("❓ Help", callback_data="nav:help"), InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
        ]
    )


def portfolio_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📈 Stocks", callback_data="nav:stocks:0"),
                InlineKeyboardButton("🏦 Mutual Funds", callback_data="nav:funds:0"),
            ],
            [
                InlineKeyboardButton("🔄 SIPs", callback_data="nav:sips"),
                InlineKeyboardButton("🥧 Allocation Chart", callback_data="chart:allocation"),
            ],
            [
                InlineKeyboardButton("📉 History Chart", callback_data="chart:portfolio_history"),
                InlineKeyboardButton("📄 Reports", callback_data="nav:reports"),
            ],
            [
                InlineKeyboardButton("🔄 Refresh", callback_data="nav:portfolio"),
                InlineKeyboardButton("❓ What do these mean?", callback_data="learn:menu"),
            ],
            [
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ],
        ]
    )


def paginated_instruments_keyboard(
    instruments: List[Instrument], prefix: str, page: int, page_size: int = 5
) -> InlineKeyboardMarkup:
    start = page * page_size
    chunk = instruments[start : start + page_size]
    rows = [
        [InlineKeyboardButton(f"{inst.symbol} — {inst.company_name[:28]}", callback_data=f"asset:view:{inst.id}")]
        for inst in chunk
    ]
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"nav:{prefix}:{page - 1}"))
    if start + page_size < len(instruments):
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"nav:{prefix}:{page + 1}"))
    if nav_row:
        rows.append(nav_row)
    rows.append(
        [
            InlineKeyboardButton("📊 Portfolio", callback_data="nav:portfolio"),
            InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def asset_detail_keyboard(
    instrument_id: str, is_stock: bool, advanced: bool = False, watched: bool = False
) -> InlineKeyboardMarkup:
    """One chart toolbar (pick a period) instead of four chart types; the rest sits behind 'Advanced'."""
    chart_type = "price" if is_stock else "nav"
    rows = [
        [
            InlineKeyboardButton(f"📈 {p}", callback_data=f"chart:{chart_type}:{instrument_id}:{p}")
            for p in ("1M", "6M", "1Y", "5Y")
        ],
        [
            InlineKeyboardButton("📉 Falls & recoveries", callback_data=f"chart:drawdown:{instrument_id}:5Y"),
        ],
        [
            InlineKeyboardButton("➕ Add transaction", callback_data=f"asset:tx:{instrument_id}"),
            InlineKeyboardButton(
                "🚫 Stop watching" if watched else "👀 Watch",
                callback_data=f"watch:{'remove_detail' if watched else 'add'}:{instrument_id}",
            ),
        ],
    ]
    if not is_stock:
        rows.insert(1, [InlineKeyboardButton("🏅 Is this fund any good?", callback_data=f"fund:score:{instrument_id}")])
    if advanced:
        rows.append(
            [
                InlineKeyboardButton("📊 Technical chart", callback_data=f"chart:tech:{instrument_id}:6M"),
                InlineKeyboardButton("⏰ Add alert", callback_data=f"asset:alert:{instrument_id}"),
            ]
        )
    else:
        rows.append([InlineKeyboardButton("🔬 Advanced", callback_data=f"asset:adv:{instrument_id}")])
    rows.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
    return InlineKeyboardMarkup(rows)


def reports_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📕 Weekly PDF", callback_data="report:pdf"),
                InlineKeyboardButton("📊 Holdings CSV", callback_data="report:holdings_csv"),
            ],
            [
                InlineKeyboardButton("🧾 Transactions CSV", callback_data="report:tx_csv"),
                InlineKeyboardButton("🔔 Alerts CSV", callback_data="report:alerts_csv"),
            ],
            [
                InlineKeyboardButton("🔄 SIPs CSV", callback_data="report:sips_csv"),
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ],
        ]
    )
