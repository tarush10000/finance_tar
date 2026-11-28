"""Inline keyboards for Telegram bot navigation."""

from typing import List

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from backend.app.models.schemas import Instrument


def home_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 My portfolio", callback_data="nav:portfolio"),
                InlineKeyboardButton("➕ Add investment", callback_data="menu:add"),
            ],
            [
                InlineKeyboardButton("📈 Stocks & ETFs", callback_data="nav:stocks:0"),
                InlineKeyboardButton("🏦 Mutual funds", callback_data="nav:funds:0"),
            ],
            [
                InlineKeyboardButton("🔄 SIPs", callback_data="nav:sips"),
                InlineKeyboardButton("🔎 Check a price", callback_data="menu:price"),
            ],
            [
                InlineKeyboardButton("⏰ Set alert", callback_data="menu:addalert"),
                InlineKeyboardButton("🔔 My alerts", callback_data="nav:alerts"),
            ],
            [
                InlineKeyboardButton("📚 Learn", callback_data="learn:menu"),
                InlineKeyboardButton("❓ Help", callback_data="nav:help"),
            ],
            [
                InlineKeyboardButton("👀 Watchlist", callback_data="nav:watchlist"),
                InlineKeyboardButton("📄 Reports", callback_data="nav:reports"),
            ],
            [InlineKeyboardButton("⚙️ Settings", callback_data="nav:settings")],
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


def asset_detail_keyboard(instrument_id: str, is_stock: bool) -> InlineKeyboardMarkup:
    chart_type = "price" if is_stock else "nav"
    rows = [
        [
            InlineKeyboardButton("1M", callback_data=f"chart:{chart_type}:{instrument_id}:1M"),
            InlineKeyboardButton("3M", callback_data=f"chart:{chart_type}:{instrument_id}:3M"),
            InlineKeyboardButton("6M", callback_data=f"chart:{chart_type}:{instrument_id}:6M"),
            InlineKeyboardButton("1Y", callback_data=f"chart:{chart_type}:{instrument_id}:1Y"),
        ],
        [
            InlineKeyboardButton("🔬 Advanced indicators", callback_data=f"asset:adv:{instrument_id}"),
            InlineKeyboardButton("📊 Technical chart", callback_data=f"chart:tech:{instrument_id}:6M"),
        ],
        [
            InlineKeyboardButton("📉 Drawdown", callback_data=f"chart:drawdown:{instrument_id}:1Y"),
        ],
        [
            InlineKeyboardButton("⏰ Add Alert", callback_data=f"asset:alert:{instrument_id}"),
            InlineKeyboardButton("➕ Add Transaction", callback_data=f"asset:tx:{instrument_id}"),
        ],
        [
            InlineKeyboardButton("👀 Watch", callback_data=f"watch:add:{instrument_id}"),
            InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
        ],
    ]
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
