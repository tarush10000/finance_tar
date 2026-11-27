"""CSV and PDF report generation for Telegram sendDocument delivery."""

import csv
import io
from typing import Any, Dict, List

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from backend.app.models.schemas import AlertEvent, SipSchedule, Transaction


def export_holdings_csv(portfolio_summary: Dict[str, Any]) -> io.BytesIO:
    text_buf = io.StringIO()
    writer = csv.writer(text_buf)
    writer.writerow(
        ["Instrument ID", "Type", "Symbol", "Name", "Units", "Avg Cost", "LTP", "Invested", "Current Value", "Unrealized P&L", "Return %", "Freshness"]
    )
    for h in portfolio_summary.get("holdings", []):
        writer.writerow(
            [
                h["instrument_id"],
                h["type"],
                h["symbol"],
                h["name"],
                h["units"],
                h["avg_cost"],
                h["ltp"],
                h["invested"],
                h["current_value"],
                h["unrealized_pnl"],
                h["return_pct"],
                h["freshness"],
            ]
        )
    out = io.BytesIO(text_buf.getvalue().encode("utf-8"))
    out.seek(0)
    return out


def export_transactions_csv(transactions: List[Transaction]) -> io.BytesIO:
    text_buf = io.StringIO()
    writer = csv.writer(text_buf)
    writer.writerow(
        ["Tx ID", "Instrument ID", "Type", "Date", "Units", "Price/NAV", "Amount", "Charges", "Taxes", "Source", "Reversal Of", "Notes"]
    )
    for t in transactions:
        writer.writerow(
            [
                t.tx_id,
                t.instrument_id,
                t.transaction_type.value,
                t.date,
                t.units,
                t.price_or_nav,
                t.amount,
                t.charges,
                t.taxes,
                t.source,
                t.reversal_of_tx_id or "",
                t.notes or "",
            ]
        )
    out = io.BytesIO(text_buf.getvalue().encode("utf-8"))
    out.seek(0)
    return out


def export_alerts_csv(events: List[AlertEvent]) -> io.BytesIO:
    text_buf = io.StringIO()
    writer = csv.writer(text_buf)
    writer.writerow(
        ["Event ID", "Rule ID", "Instrument ID", "Rule Type", "Triggered Value", "Threshold", "Triggered At", "Status", "Message"]
    )
    for e in events:
        writer.writerow(
            [
                e.event_id,
                e.rule_id,
                e.instrument_id,
                e.rule_type.value,
                e.triggered_value,
                e.threshold_value or "",
                e.triggered_at.isoformat(),
                e.delivery_status.value,
                e.message,
            ]
        )
    out = io.BytesIO(text_buf.getvalue().encode("utf-8"))
    out.seek(0)
    return out


def export_sips_csv(sips: List[SipSchedule]) -> io.BytesIO:
    text_buf = io.StringIO()
    writer = csv.writer(text_buf)
    writer.writerow(["SIP ID", "Scheme", "Amount", "Frequency", "Day", "Start Date", "Status", "Allotted Instalments"])
    for s in sips:
        writer.writerow(
            [
                s.sip_id,
                s.scheme_name,
                s.amount,
                s.frequency.value,
                s.day_of_month,
                s.start_date,
                s.status.value,
                len([i for i in s.instalments if i.status.value == "ALLOTTED"]),
            ]
        )
    out = io.BytesIO(text_buf.getvalue().encode("utf-8"))
    out.seek(0)
    return out


def export_portfolio_pdf(portfolio_summary: Dict[str, Any]) -> io.BytesIO:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    styles = getSampleStyleSheet()
    elements: List[Any] = []

    elements.append(Paragraph("Investment Monitor — Portfolio Report", styles["Title"]))
    elements.append(
        Paragraph(
            f"As of: {portfolio_summary['as_of']} | Data Status: {portfolio_summary['data_status']}",
            styles["Normal"],
        )
    )
    elements.append(Spacer(1, 12))

    xirr_str = f"{portfolio_summary['xirr_pct']}%" if portfolio_summary.get("xirr_pct") is not None else "N/A"
    summary_rows = [
        ["Metric", "Value"],
        ["Current Value", f"INR {portfolio_summary['current_value']:,.2f}"],
        ["Net Invested", f"INR {portfolio_summary['net_invested']:,.2f}"],
        ["Unrealized P&L", f"INR {portfolio_summary['unrealized_pnl']:+,.2f}"],
        ["Realized P&L", f"INR {portfolio_summary['realized_pnl']:+,.2f}"],
        ["Absolute Return", f"{portfolio_summary['return_pct']:+.2f}%"],
        ["Portfolio XIRR", xirr_str],
        ["Allocation (Stocks / MF)", f"{portfolio_summary['stocks_allocation_pct']}% / {portfolio_summary['funds_allocation_pct']}%"],
    ]
    t = Table(summary_rows, hAlign="LEFT", colWidths=[200, 220])
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(t)
    elements.append(Spacer(1, 18))

    elements.append(Paragraph("Holdings Breakdown", styles["Heading2"]))
    h_rows = [["Symbol", "Type", "Units", "Avg Cost", "LTP", "Value (INR)", "Return %"]]
    for h in portfolio_summary.get("holdings", []):
        h_rows.append(
            [
                h["symbol"][:16],
                h["type"],
                f"{h['units']:.2f}",
                f"{h['avg_cost']:,.2f}",
                f"{h['ltp']:,.2f}",
                f"{h['current_value']:,.2f}",
                f"{h['return_pct']:+.2f}%",
            ]
        )
    ht = Table(h_rows, hAlign="LEFT")
    ht.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(ht)
    elements.append(Spacer(1, 14))
    elements.append(
        Paragraph(
            "Disclaimer: Personal research & monitoring report generated deterministically from stored ledger and market data. Not investment advice.",
            styles["Italic"],
        )
    )

    doc.build(elements)
    buf.seek(0)
    return buf
