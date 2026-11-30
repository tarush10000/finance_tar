"""Fund scorecard rules and AMFI expense-ratio parsing (deterministic, offline)."""

import io
import zipfile
from datetime import date, timedelta
from typing import List, Tuple

import httpx
import numpy as np
import pytest

from backend.app.analysis.fund_scorecard import benchmark_for, build_scorecard, fund_kind
from backend.app.data_sources.amfi_ter import (
    AmfiTerProvider,
    latest_per_scheme,
    normalize_scheme_name,
    parse_ter_xlsx,
    pick_scheme,
)
from backend.app.database.connection import InMemoryDatabase

END = date(2026, 11, 27)


def paired(years: float, bench_pct: float, fund_pct: float, beta: float = 0.8, vol: float = 0.009, seed: int = 7):
    """Benchmark and fund driven by the SAME market noise (fund = beta x market + its own drift), so the
    relationship between them is exactly what each test says it is."""
    n = int(years * 365)
    noise = np.random.default_rng(seed).normal(0, vol, n)
    mu_b, mu_f = (1 + bench_pct / 100) ** (1 / 365) - 1, (1 + fund_pct / 100) ** (1 / 365) - 1
    dates = [(END - timedelta(days=n - 1 - i)).isoformat() for i in range(n)]
    b, f, bv, fv = 100.0, 100.0, [], []
    for i in range(n):
        b *= 1 + mu_b + noise[i]
        f *= 1 + mu_f + beta * noise[i]
        bv.append(b)
        fv.append(f)
    return dates, fv, bv


TER_OK = {"direct_ter": 0.6, "regular_ter": 1.4, "date": "2026-11-01"}


def card(fund_pct, bench_pct, years=10, plan="Direct", ter=TER_OK, name="Test Flexi Cap Fund",
         category="Equity Scheme - Flexi Cap Fund", bench_years=None, value=None, beta=0.8):
    dates, fv, bv = paired(years, bench_pct, fund_pct, beta=beta)
    if bench_years:  # benchmark with only a short history
        keep = int(bench_years * 365)
        bd, bv = dates[-keep:], bv[-keep:]
    else:
        bd = dates
    return build_scorecard(name, category, plan, dates, fv, bench=("Nifty 50", bd, bv), ter=ter, holding_value=value)


def by_key(c):
    return {k["key"]: k["ok"] for k in c["checks"]}


def test_strong_when_it_beats_the_benchmark_consistently():
    c = card(fund_pct=16, bench_pct=10)
    assert c["verdict"] == "Strong"
    assert by_key(c)["alpha"] is True and by_key(c)["consistency"] is True


def test_trailing_the_benchmark_caps_the_rating_even_if_easy_checks_pass():
    c = card(fund_pct=7, bench_pct=12)
    assert by_key(c)["alpha"] is False
    assert by_key(c)["history"] and by_key(c)["cost"] and by_key(c)["plan"]  # easy checks all pass...
    assert c["verdict"] in ("Average", "Weak, worth reviewing")  # ...but it can never be Good or Strong


def _checks(**ok):
    return [{"key": k, "ok": v, "title": k, "detail": ""} for k, v in ok.items()]


def test_verdict_rules_directly():
    from backend.app.analysis.fund_scorecard import verdict_from_checks as verdict

    # real-world case (Axis Large Cap, Nov 2026): fails alpha but passes everything else -> capped, with a reason
    v, why = verdict("active_equity", "Direct", 13, _checks(history=True, cost=True, plan=True, alpha=False,
                                                           consistency=True, risk_adjusted=True, downside=True))
    assert v == "Average" and "trails its benchmark" in why
    assert verdict("active_equity", "Direct", 13, _checks(alpha=True, consistency=True, risk_adjusted=True, downside=True))[0] == "Strong"
    assert verdict("active_equity", "Direct", 13, _checks(alpha=True, consistency=True, risk_adjusted=False, downside=False))[0] == "Good"
    assert verdict("active_equity", "Direct", 13, _checks(alpha=True, consistency=False, risk_adjusted=False, downside=False))[0] == "Average"
    assert verdict("active_equity", "Direct", 13, _checks(alpha=False, consistency=False, risk_adjusted=False, downside=False))[0].startswith("Weak")
    # unknowns don't count for or against; too few known performance checks means no verdict at all
    assert verdict("active_equity", "Direct", 13, _checks(alpha=True, consistency=None, risk_adjusted=None, downside=None))[0] == "Not enough data to judge performance"
    # expensive: one level down with a reason; Regular plan is NOT a quality hit
    good = _checks(alpha=True, consistency=True, risk_adjusted=True, downside=True)
    assert verdict("active_equity", "Direct", 13, good + _checks(cost=False)) == ("Good", "Its expense ratio is high, which lowers the rating.")
    assert verdict("active_equity", "Regular", 13, good + _checks(cost=False))[0] == "Strong"
    assert verdict("active_equity", "Direct", 1.5, good)[0] == "Too new to judge"
    assert verdict("other", "Direct", 13, [])[0].startswith("Scorecard is built")


def test_no_strong_verdict_when_performance_cannot_be_judged():
    """Regression: a too-short benchmark used to leave only cost/plan/history, giving 'Strong 3 of 3'."""
    c = card(fund_pct=16, bench_pct=10, years=10, bench_years=1.0)
    assert c["verdict"] == "Not enough data to judge performance"


def test_young_fund_is_too_new_to_judge():
    c = card(fund_pct=20, bench_pct=10, years=2)
    assert c["verdict"] == "Too new to judge"


def test_high_cost_lowers_the_rating_but_regular_plan_does_not():
    base = card(fund_pct=16, bench_pct=10)
    pricey = card(fund_pct=16, bench_pct=10, ter={"direct_ter": 1.8, "regular_ter": 2.4, "date": "x"})
    assert by_key(pricey)["cost"] is False and pricey["verdict"] == "Good" and base["verdict"] == "Strong"
    regular = card(fund_pct=16, bench_pct=10, plan="Regular")
    assert by_key(regular)["plan"] is False and regular["verdict"] == "Strong"  # flagged as an action, not a quality hit


def test_regular_plan_is_judged_on_the_cost_you_actually_pay_and_shows_the_saving():
    c = card(fund_pct=16, bench_pct=10, plan="Regular", value=200_000)
    cost = next(k for k in c["checks"] if k["key"] == "cost")
    assert cost["ok"] is False and "1.40%" in cost["detail"] and "Regular" in cost["detail"]  # 1.4% > 1% limit
    assert c["cost"]["annual_saving_inr"] == pytest.approx(200_000 * 0.8 / 100)
    assert "₹1,600" in next(k for k in c["checks"] if k["key"] == "plan")["detail"]


def test_index_fund_judged_on_tracking_and_cost_not_alpha():
    c = card(fund_pct=11.5, bench_pct=12, name="Test Nifty 50 Index Fund", category="Other Scheme - Index Funds",
             ter={"direct_ter": 0.2, "regular_ter": 0.4, "date": "x"})
    assert fund_kind("Other Scheme - Index Funds", "Test Nifty 50 Index Fund") == "index"
    assert "alpha" not in by_key(c) and by_key(c)["tracking"] is True and c["verdict"] == "Strong"
    expensive = card(fund_pct=11.5, bench_pct=12, name="Test Nifty 50 Index Fund", category="Other Scheme - Index Funds",
                     ter={"direct_ter": 0.9, "regular_ter": 1.2, "date": "x"})
    assert expensive["verdict"] == "Good"  # tracks fine, but the whole point of an index fund is low cost


def test_overseas_and_non_equity_funds_are_not_scored_against_nifty():
    assert benchmark_for("Equity Scheme - Flexi Cap Fund", "Parag Parikh Flexi Cap Fund") == ("NIFTYBEES.NS", "Nifty 50")
    assert benchmark_for("Equity Scheme - Large Cap Fund", "ICICI Prudential US Bluechip Equity Fund") is None
    assert benchmark_for("Other Scheme - FoF Overseas", "Edelweiss US Technology Equity FoF") is None
    assert benchmark_for("Debt Scheme - Liquid Fund", "SBI Liquid Fund") is None
    assert benchmark_for("Equity Scheme - Small Cap Fund", "Nippon India Small Cap Fund")[0] == "NIFTYSMLCAP250.NS"
    assert benchmark_for("Equity Scheme - Mid Cap Fund", "HDFC Mid Cap Fund")[0] == "MOM100.NS"
    assert benchmark_for("Equity Scheme - Large & Mid Cap Fund", "X Large & Mid Cap Fund")[0] == "NIFTYBEES.NS"
    fd, fv = paired(8, 10, 12)[:2]
    c = build_scorecard("ICICI Prudential US Bluechip Equity Fund", "Equity Scheme - Large Cap Fund", "Direct", fd, fv, ter=TER_OK)
    assert c["kind"] == "other" and c["total"] == 0 and "equity funds" in c["verdict"]


def test_too_little_data():
    c = build_scorecard("X", "Equity Scheme - Flexi Cap Fund", "Direct", ["2026-01-01"], [10.0])
    assert c["verdict"] == "Not enough data"


# --------------------------------------------------------------------------- AMFI expense ratios


def test_name_normalisation_and_strict_matching():
    assert normalize_scheme_name("Parag Parikh Flexi Cap Fund - Direct Plan - Growth") == "parag parikh flexi cap fund"
    schemes = latest_per_scheme([
        {"Scheme_Name": "UTI Nifty 50 Index Fund", "SchemeCat_Desc": "x", "D_TER": "0.25", "R_TER": "0.31", "TER_Date": "2026-11-27"},
        {"Scheme_Name": "UTI - Nifty Next 50 Index Fund", "SchemeCat_Desc": "x", "D_TER": "0.47", "R_TER": "0.9", "TER_Date": "2026-11-27"},
        {"Scheme_Name": "Kotak Flexicap Fund", "SchemeCat_Desc": "x", "D_TER": "0.55", "R_TER": "1.5", "TER_Date": "2026-11-27"},
    ])
    # the two UTI funds differ by one word and must never be confused (regression: Nifty 50 got Next 50's TER)
    assert pick_scheme(schemes, "UTI Nifty 50 Index Fund - Direct Plan - Growth")["direct_ter"] == 0.25
    assert pick_scheme(schemes, "UTI Nifty Next 50 Index Fund - Direct Plan - Growth")["direct_ter"] == 0.47
    assert pick_scheme(schemes, "Kotak Flexi Cap Fund - Direct Plan - Growth")["direct_ter"] == 0.55  # spelling variant
    assert pick_scheme(schemes, "UTI Nifty Index Fund - Direct Plan - Growth") is None  # subset: refuse, don't guess
    assert pick_scheme(schemes, "Something Else Fund") is None


def test_latest_row_per_scheme_wins():
    rows = [
        {"Scheme_Name": "A Fund", "D_TER": "0.9", "R_TER": "1.9", "TER_Date": "2026-11-01", "SchemeCat_Desc": "c"},
        {"Scheme_Name": "A Fund", "D_TER": "0.7", "R_TER": "1.7", "TER_Date": "2026-11-20", "SchemeCat_Desc": "c"},
        {"Scheme_Name": "A Fund", "D_TER": "0.8", "R_TER": "1.8", "TER_Date": "2026-11-10", "SchemeCat_Desc": "c"},
    ]
    assert latest_per_scheme(rows)["a fund"]["direct_ter"] == 0.7


HEADERS = ["NSDL Scheme Code", "Scheme Name", "Scheme Type", "Scheme Category", "TER Date",
           "Regular Plan - Base Expense Ratio (BER) (%)", "Regular Plan - Brokerage cost (%)",
           "Regular Plan - Transaction Cost incurred for the purpose of execution of trade (%)",
           "Regular Plan - Statutory Levies (including GST) (%)", "Regular Plan - Total TER (%)",
           "Direct Plan - Base Expense Ratio (BER) (%)", "Direct Plan - Brokerage cost (%)",
           "Direct Plan - Transaction Cost incurred for the purpose of execution of trade (%)",
           "Direct Plan - Statutory Levies (including GST) (%)", "Direct Plan - Total TER (%)"]


def make_xlsx(rows: List[List[str]], headers: List[str] = HEADERS) -> bytes:
    def cell(ref, v):
        return f'<c r="{ref}" t="str"><v>{v}</v></c>'

    cols = "ABCDEFGHIJKLMNO"
    body = ""
    for i, row in enumerate([headers] + rows, start=1):
        body += f'<row r="{i}">' + "".join(cell(f"{cols[j]}{i}", v) for j, v in enumerate(row)) + "</row>"
    xml = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           f"<sheetData>{body}</sheetData></worksheet>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", xml)
    return buf.getvalue()


def ter_row(name, date_serial, reg, direct):
    return ["C", name, "Open Ended", "Equity Scheme - Flexi Cap Fund", str(date_serial), "0", "0", "0", "0", str(reg), "0", "0", "0", "0", str(direct)]


def test_parse_ter_xlsx_converts_excel_dates_and_maps_columns():
    rows = parse_ter_xlsx(make_xlsx([ter_row("A Flexi Cap Fund", 46328, 1.3, 0.7)]))
    assert rows == [{"Scheme_Name": "A Flexi Cap Fund", "SchemeCat_Desc": "Equity Scheme - Flexi Cap Fund",
                     "TER_Date": "2026-11-02", "R_TER": "1.3", "D_TER": "0.7"}]  # serial 46328 = Mon 2 Nov 2026
    with pytest.raises(ValueError):
        parse_ter_xlsx(make_xlsx([["a", "b"]], headers=["Scheme Name", "Other"]))  # layout change is loud, not silent


def amfi_transport(calls: dict, fail_excel: bool = False):
    xlsx = make_xlsx([ter_row("Test Flexi Cap Fund", 46320, 1.9, 1.0), ter_row("Test Flexi Cap Fund", 46328, 1.4, 0.7)])

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        calls[p] = calls.get(p, 0) + 1
        if p == "/api/populate-mf":
            return httpx.Response(200, json=[{"mfId": "7", "mfName": "Test Mutual Fund"}, {"mfId": "8", "mfName": "Other Mutual Fund"}])
        if p == "/api/populate-ter-month":
            return httpx.Response(200, json=[{"MonthYear": "November-2026", "MonthNumber": "11-2026"}])
        if p == "/api/populate-te-rdata-revised":
            assert req.url.params["excel"] == "true" and req.url.params["MF_ID"] == "7"
            return httpx.Response(500) if fail_excel else httpx.Response(200, content=xlsx)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_ter_provider_fetches_once_then_serves_from_cache():
    calls: dict = {}
    db = InMemoryDatabase()
    p = AmfiTerProvider(db, transport=amfi_transport(calls))
    r = await p.lookup("Test Mutual Fund", "Test Flexi Cap Fund - Direct Plan - Growth")
    assert r["direct_ter"] == 0.7 and r["regular_ter"] == 1.4 and r["date"] == "2026-11-02"  # newest row of the two
    again = await AmfiTerProvider(db, transport=amfi_transport(calls)).lookup("Test Mutual Fund", "Test Flexi Cap Fund")
    assert again["direct_ter"] == 0.7
    assert calls["/api/populate-te-rdata-revised"] == 1 and calls["/api/populate-mf"] == 1  # second lookup: all cached


@pytest.mark.asyncio
async def test_failed_download_is_not_cached_and_returns_none():
    calls: dict = {}
    db = InMemoryDatabase()
    assert await AmfiTerProvider(db, transport=amfi_transport(calls, fail_excel=True)).lookup("Test Mutual Fund", "Test Flexi Cap Fund") is None
    assert await db["ter_cache"].find_one({"_id": "7"}) is None  # nothing cached, so the next call retries
    ok = await AmfiTerProvider(db, transport=amfi_transport(calls)).lookup("Test Mutual Fund", "Test Flexi Cap Fund")
    assert ok["direct_ter"] == 0.7


@pytest.mark.asyncio
async def test_unknown_amc_returns_none():
    p = AmfiTerProvider(InMemoryDatabase(), transport=amfi_transport({}))
    assert await p.lookup("Nonexistent Capital Mutual Fund", "X Fund") is None
    assert await p.lookup(None, "X Fund") is None
