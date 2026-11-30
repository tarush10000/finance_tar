"""Server-side Matplotlib chart generation for Telegram sendPhoto delivery."""

import io
import os
from typing import Dict, List, Optional, Tuple

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from backend.app.calculations.indicators import rsi_wilder, sma
from backend.app.models.schemas import PortfolioSnapshot

# Crisp, mobile-readable palette
BG_COLOR = "#0F172A"
PANEL_COLOR = "#1E293B"
TEXT_COLOR = "#F8FAFC"
MUTED_COLOR = "#94A3B8"
ACCENT_BLUE = "#38BDF8"
ACCENT_GREEN = "#22C55E"
ACCENT_RED = "#EF4444"
ACCENT_AMBER = "#F59E0B"
ACCENT_PURPLE = "#A78BFA"
GRID_COLOR = "#334155"


def _apply_theme(fig: plt.Figure, ax: plt.Axes) -> None:
    fig.patch.set_facecolor(BG_COLOR)
    ax.set_facecolor(PANEL_COLOR)
    ax.tick_params(colors=MUTED_COLOR, labelsize=9)
    ax.xaxis.label.set_color(MUTED_COLOR)
    ax.yaxis.label.set_color(MUTED_COLOR)
    ax.title.set_color(TEXT_COLOR)
    for spine in ax.spines.values():
        spine.set_color(GRID_COLOR)
    ax.grid(True, linestyle="--", alpha=0.35, color=GRID_COLOR)


def _to_png_bytes(fig: plt.Figure) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


def _overlay_position(
    ax: plt.Axes,
    dates: List[str],
    avg_cost: Optional[float],
    buys: Optional[List[Tuple[str, float]]],
) -> None:
    """Draw the investor's own average cost and buy points on a chart."""
    if avg_cost and avg_cost > 0:
        ax.axhline(avg_cost, color=ACCENT_AMBER, linestyle="--", linewidth=1.3, label=f"Your average cost ₹{avg_cost:,.2f}")
    if buys and dates:
        lo, hi = dates[0], dates[-1]
        pts = [(d, p) for d, p in buys if lo <= d <= hi]
        if pts:
            ax.scatter(
                pd.to_datetime([d for d, _ in pts]), [p for _, p in pts],
                color=ACCENT_PURPLE, edgecolor=TEXT_COLOR, s=46, zorder=5, label="Your purchases",
            )


def drawdown_info(dates: List[str], values: List[float]) -> Dict[str, object]:
    """Worst peak-to-trough fall in the series, and whether/when it recovered."""
    s = pd.Series(values, dtype=float)
    if len(s) < 2:
        return {"max_dd": 0.0}
    peak = s.cummax()
    dd = (s - peak) / peak * 100.0
    t_idx = int(dd.values.argmin())
    p_idx = int(s.iloc[: t_idx + 1].values.argmax())
    recovered = None
    for i in range(t_idx, len(s)):
        if s.iloc[i] >= s.iloc[p_idx]:
            recovered = dates[i]
            break
    return {
        "max_dd": abs(float(dd.iloc[t_idx])),
        "peak": dates[p_idx],
        "trough": dates[t_idx],
        "recovered": recovered,
    }


def _fmt_month(d: str) -> str:
    return pd.Timestamp(d).strftime("%b %Y")


def chart_caption(
    symbol: str,
    period: str,
    dates: List[str],
    values: List[float],
    avg_cost: Optional[float] = None,
) -> str:
    """Plain-English summary shown under a chart."""
    if len(values) < 2 or values[0] <= 0:
        return f"{symbol} — {period}"
    first, last, high = values[0], values[-1], max(values)
    chg = (last - first) / first * 100.0
    lines = [f"{symbol} · {period}", f"{'Up' if chg >= 0 else 'Down'} {abs(chg):.1f}% over this period (₹{first:,.2f} → ₹{last:,.2f})."]
    below_high = (high - last) / high * 100.0
    lines.append("Right at its high for this period." if below_high < 1 else f"Now {below_high:.1f}% below its high for this period.")
    info = drawdown_info(dates, values)
    if info["max_dd"] >= 5:
        tail = (
            f"recovered by {_fmt_month(str(info['recovered']))}"
            if info.get("recovered")
            else "not fully recovered yet"
        )
        lines.append(f"Worst fall: {info['max_dd']:.0f}% ({_fmt_month(str(info['peak']))} → {_fmt_month(str(info['trough']))}), {tail}.")
    if avg_cost and avg_cost > 0:
        mine = (last - avg_cost) / avg_cost * 100.0
        lines.append(f"You paid ₹{avg_cost:,.2f} on average → you're {'up' if mine >= 0 else 'down'} {abs(mine):.1f}%.")
    return "\n".join(lines)


def render_price_chart(
    symbol: str,
    dates: List[str],
    closes: List[float],
    period_label: str,
    freshness: str,
    highs: Optional[List[float]] = None,
    lows: Optional[List[float]] = None,
    avg_cost: Optional[float] = None,
    buys: Optional[List[Tuple[str, float]]] = None,
) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(9, 5))
    _apply_theme(fig, ax)

    dt_index = pd.to_datetime(dates)
    ax.plot(dt_index, closes, color=ACCENT_BLUE, linewidth=2.0, label="Close (₹)")
    if highs and lows and len(highs) == len(closes):
        ax.fill_between(dt_index, lows, highs, color=ACCENT_BLUE, alpha=0.12, label="Day Range")
    _overlay_position(ax, dates, avg_cost, buys)

    ax.set_title(f"{symbol} — Price ({period_label})", fontsize=13, fontweight="bold", pad=12)
    ax.set_ylabel("Price (INR ₹)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)
    ax.legend(facecolor=PANEL_COLOR, edgecolor=GRID_COLOR, labelcolor=TEXT_COLOR, fontsize=9)

    date_range = f"{dates[0]} to {dates[-1]}" if dates else "N/A"
    fig.text(
        0.01,
        0.01,
        f"Range: {date_range} | Status: {freshness} | Currency: INR",
        color=MUTED_COLOR,
        fontsize=8,
    )
    return _to_png_bytes(fig)


def render_technical_chart(
    symbol: str,
    dates: List[str],
    closes: List[float],
    period_label: str,
    freshness: str,
) -> io.BytesIO:
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(9, 6.5), sharex=True, gridspec_kw={"height_ratios": [2.2, 1]}
    )
    _apply_theme(fig, ax1)
    _apply_theme(fig, ax2)

    dt_index = pd.to_datetime(dates)
    s = pd.Series(closes, dtype=float)
    s20 = sma(s, 20)
    s50 = sma(s, 50)
    s200 = sma(s, 200)
    rsi14 = rsi_wilder(s, 14)

    ax1.plot(dt_index, closes, color=TEXT_COLOR, linewidth=1.8, label="Close")
    if not s20.dropna().empty:
        ax1.plot(dt_index, s20, color=ACCENT_BLUE, linewidth=1.2, label="SMA 20")
    if not s50.dropna().empty:
        ax1.plot(dt_index, s50, color=ACCENT_AMBER, linewidth=1.2, label="SMA 50")
    if not s200.dropna().empty:
        ax1.plot(dt_index, s200, color=ACCENT_PURPLE, linewidth=1.2, label="SMA 200")
    ax1.set_title(f"{symbol} — Technicals ({period_label})", fontsize=13, fontweight="bold")
    ax1.set_ylabel("INR (₹)")
    ax1.legend(facecolor=PANEL_COLOR, edgecolor=GRID_COLOR, labelcolor=TEXT_COLOR, fontsize=8, loc="upper left")

    ax2.plot(dt_index, rsi14, color=ACCENT_GREEN, linewidth=1.5, label="RSI(14)")
    ax2.axhline(70, color=ACCENT_RED, linestyle="--", linewidth=0.9, alpha=0.8)
    ax2.axhline(30, color=ACCENT_BLUE, linestyle="--", linewidth=0.9, alpha=0.8)
    ax2.set_ylim(0, 100)
    ax2.set_ylabel("RSI(14)")
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)

    fig.text(0.01, 0.01, f"Status: {freshness} | Wilder RSI(14)", color=MUTED_COLOR, fontsize=8)
    return _to_png_bytes(fig)


def render_nav_chart(
    scheme_name: str,
    scheme_code: str,
    dates: List[str],
    navs: List[float],
    period_label: str,
    freshness: str,
    avg_cost: Optional[float] = None,
    buys: Optional[List[Tuple[str, float]]] = None,
) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(9, 5))
    _apply_theme(fig, ax)

    dt_index = pd.to_datetime(dates)
    ax.plot(dt_index, navs, color=ACCENT_GREEN, linewidth=2.0, label="NAV (₹)")
    ax.fill_between(dt_index, navs, min(navs), color=ACCENT_GREEN, alpha=0.10)
    _overlay_position(ax, dates, avg_cost, buys)

    short_name = scheme_name[:48] + "..." if len(scheme_name) > 48 else scheme_name
    ax.set_title(f"{short_name} ({scheme_code}) — {period_label}", fontsize=11.5, fontweight="bold")
    ax.set_ylabel("NAV (INR ₹)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)
    ax.legend(facecolor=PANEL_COLOR, edgecolor=GRID_COLOR, labelcolor=TEXT_COLOR, fontsize=9)
    fig.text(
        0.01,
        0.01,
        f"Note: Mutual fund NAV is published once daily | Status: {freshness}",
        color=MUTED_COLOR,
        fontsize=8,
    )
    return _to_png_bytes(fig)


def render_allocation_chart(stocks_value: float, funds_value: float) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(7.5, 5))
    fig.patch.set_facecolor(BG_COLOR)
    ax.set_facecolor(BG_COLOR)

    labels = []
    sizes = []
    colors = []
    if stocks_value > 0:
        labels.append(f"Stocks\n₹{stocks_value:,.0f}")
        sizes.append(stocks_value)
        colors.append(ACCENT_BLUE)
    if funds_value > 0:
        labels.append(f"Mutual Funds\n₹{funds_value:,.0f}")
        sizes.append(funds_value)
        colors.append(ACCENT_GREEN)
    if not sizes:
        labels, sizes, colors = ["No Holdings"], [1.0], [MUTED_COLOR]

    wedges, texts, autotexts = ax.pie(
        sizes,
        labels=labels,
        colors=colors,
        autopct="%1.1f%%",
        startangle=140,
        wedgeprops={"width": 0.45, "edgecolor": BG_COLOR, "linewidth": 2},
        textprops={"color": TEXT_COLOR, "fontsize": 10},
    )
    for at in autotexts:
        at.set_color(BG_COLOR)
        at.set_fontweight("bold")
    ax.set_title("Portfolio Asset Allocation", color=TEXT_COLOR, fontsize=13, fontweight="bold")
    return _to_png_bytes(fig)


def render_portfolio_history_chart(snapshots: List[PortfolioSnapshot]) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(9, 5))
    _apply_theme(fig, ax)

    dates = pd.to_datetime([s.date for s in snapshots])
    invested = [s.total_invested for s in snapshots]
    value = [s.current_value for s in snapshots]

    ax.plot(dates, value, color=ACCENT_GREEN, linewidth=2.2, label="Portfolio Value (₹)")
    ax.plot(dates, invested, color=ACCENT_AMBER, linewidth=1.6, linestyle="--", label="Net Invested (₹)")
    ax.set_title("Portfolio Valuation History", fontsize=13, fontweight="bold")
    ax.set_ylabel("INR (₹)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)
    ax.legend(facecolor=PANEL_COLOR, edgecolor=GRID_COLOR, labelcolor=TEXT_COLOR, fontsize=9)
    return _to_png_bytes(fig)


def render_comparison_chart(
    series_map: Dict[str, Tuple[List[str], List[float]]], period_label: str
) -> io.BytesIO:
    """Plot normalized growth of ₹100 across multiple stocks or mutual funds."""
    fig, ax = plt.subplots(figsize=(9, 5))
    _apply_theme(fig, ax)

    palette = [ACCENT_BLUE, ACCENT_GREEN, ACCENT_AMBER, ACCENT_PURPLE, ACCENT_RED]
    for idx, (label, (dates, values)) in enumerate(series_map.items()):
        if not dates or not values or values[0] <= 0:
            continue
        base = values[0]
        indexed = [(v / base) * 100.0 for v in values]
        ax.plot(
            pd.to_datetime(dates),
            indexed,
            color=palette[idx % len(palette)],
            linewidth=2.0,
            label=label[:32],
        )

    ax.set_title(f"Normalized Growth of ₹100 ({period_label})", fontsize=13, fontweight="bold")
    ax.set_ylabel("Indexed Value (Base = ₹100)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)
    ax.legend(facecolor=PANEL_COLOR, edgecolor=GRID_COLOR, labelcolor=TEXT_COLOR, fontsize=9)
    return _to_png_bytes(fig)


def render_drawdown_chart(title: str, dates: List[str], values: List[float]) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(9, 4.5))
    _apply_theme(fig, ax)

    s = pd.Series(values, dtype=float)
    dd = ((s - s.cummax()) / s.cummax()) * 100.0
    dt_index = pd.to_datetime(dates)
    ax.fill_between(dt_index, dd, 0, color=ACCENT_RED, alpha=0.35)
    ax.plot(dt_index, dd, color=ACCENT_RED, linewidth=1.5, label="Drawdown (%)")
    ax.set_title(f"{title} — Drawdown from Peak", fontsize=13, fontweight="bold")
    ax.set_ylabel("Drawdown (%)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    fig.autofmt_xdate(rotation=25)
    return _to_png_bytes(fig)
