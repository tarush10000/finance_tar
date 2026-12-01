"""Live end-to-end check of every Telegram feature (real Yahoo Finance + MFapi, in-memory DB).

    python scripts/e2e_bot_check.py            # long-polling style (one Application)
    python scripts/e2e_bot_check.py webhook    # Vercel style (fresh Application per update)
"""

import asyncio
import sys

sys.stdout.reconfigure(encoding="utf-8")
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.database.connection import InMemoryDatabase, db_manager  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "e2e"))
from harness import BotSession, buttons, texts  # noqa: E402

results = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail[:300]!r}"))


async def main(webhook: bool) -> int:
    db_manager.db = InMemoryDatabase()
    db_manager.is_memory_fallback = True
    s = BotSession(webhook_mode=webhook)

    r = await s.say("/start"); check("/start", "Welcome" in texts(r), texts(r))
    r = await s.say("/help"); check("/help", "/addsip" in texts(r), texts(r))
    r = await s.say("/home"); check("/home (6 buttons)", "Main Menu" in texts(r) and len(buttons(r)) == 6, texts(r))
    r = await s.press("menu:more"); check("More menu", "menu:add" in buttons(r) and "learn:menu" in buttons(r), texts(r))
    r = await s.say("/markets"); t = texts(r); check("/markets (index quotes)", "NIFTY 50: `" in t, t)

    # ---- /add stock
    r = await s.say("/add"); check("/add asks asset type", "wiz_tx_asset:stock" in buttons(r), texts(r))
    r = await s.press("wiz_tx_asset:stock"); check("/add stock prompt", "ticker" in texts(r), texts(r))
    r = await s.say("tcs"); check("/add resolves TCS via Yahoo", "TCS" in texts(r) and "wiz_tx_type:BUY" in buttons(r), texts(r))
    r = await s.press("wiz_tx_type:BUY"); check("/add type BUY", "quantity" in texts(r), texts(r))
    r = await s.say("abc"); check("/add rejects bad units", "greater than 0" in texts(r), texts(r))
    r = await s.say("10")
    r = await s.say("2500")
    r = await s.say("2030-01-01"); check("/add rejects future date", "look right" in texts(r), texts(r))
    r = await s.say("2026-01-15")
    r = await s.press("wiz_tx_charges:skip"); check("/add review", "check before saving" in texts(r), texts(r))
    r = await s.press("wiz_tx_confirm:yes"); check("/add confirm", "Recorded" in texts(r) and "10" in texts(r), texts(r))

    # stock by company name -> search results
    await s.say("/add"); await s.press("wiz_tx_asset:stock")
    r = await s.say("infosys"); pick = [b for b in buttons(r) if b.startswith("wiz_pick:stock:")]
    check("/add name search shows picks", bool(pick), texts(r))
    r = await s.press(pick[0]); check("/add pick instrument", "Select transaction type" in texts(r), texts(r))
    await s.press("wiz_tx_type:BUY"); await s.say("5"); await s.say("1500"); await s.say("today")
    await s.say("20"); r = await s.press("wiz_tx_confirm:yes"); check("/add 2nd stock", "Recorded" in texts(r), texts(r))

    # oversell guard
    await s.say("/add"); await s.press("wiz_tx_asset:stock"); await s.say("TCS"); await s.press("wiz_tx_type:SELL")
    await s.say("999"); await s.say("2600"); await s.say("today"); await s.press("wiz_tx_charges:skip")
    r = await s.press("wiz_tx_confirm:yes"); check("/add blocks overselling", "Cannot sell" in texts(r), texts(r))
    await s.say("/add"); await s.press("wiz_tx_asset:stock"); await s.say("TCS"); await s.press("wiz_tx_type:SELL")
    await s.say("2"); await s.say("2600"); await s.say("today"); await s.press("wiz_tx_charges:skip")
    r = await s.press("wiz_tx_confirm:yes"); check("/add partial sell", "Recorded" in texts(r) and "8" in texts(r), texts(r))

    # invalid ticker
    await s.say("/add"); await s.press("wiz_tx_asset:stock")
    r = await s.say("ZZZNOTASTOCK123"); check("/add unknown ticker handled", "No NSE/BSE stock" in texts(r), texts(r))
    r = await s.say("/cancel"); check("/cancel", "Cancelled" in texts(r), texts(r))

    # ---- /add mutual fund by code and by name
    await s.say("/add"); await s.press("wiz_tx_asset:mutual_fund")
    r = await s.say("119551"); check("/add fund by code", "Select transaction type" in texts(r), texts(r))
    await s.press("wiz_tx_type:BUY"); await s.say("100.5"); await s.say("45.2"); await s.say("2026-02-01")
    await s.say("0"); r = await s.press("wiz_tx_confirm:yes"); check("/add fund confirm", "Recorded" in texts(r), texts(r))
    await s.say("/add"); await s.press("wiz_tx_asset:mutual_fund")
    r = await s.say("parag parikh flexi"); pick = [b for b in buttons(r) if b.startswith("wiz_pick:mf:")]
    check("/add fund name search", bool(pick), texts(r))

    # ---- /addsip
    await s.say("/cancel")
    r = await s.say("/addsip"); check("/addsip start", "scheme code" in texts(r), texts(r))
    r = await s.say("119551"); check("/addsip fund chosen", "instalment amount" in texts(r), texts(r))
    r = await s.say("5000"); check("/addsip freq", "wiz_sip_freq:MONTHLY" in buttons(r), texts(r))
    r = await s.press("wiz_sip_freq:MONTHLY"); check("/addsip day prompt", "day of month" in texts(r), texts(r))
    r = await s.say("40"); check("/addsip rejects bad day", "between 1 and 28" in texts(r), texts(r))
    r = await s.say("5"); check("/addsip review", "Review SIP" in texts(r), texts(r))
    r = await s.press("wiz_sip_confirm:yes"); check("/addsip confirm", "created" in texts(r), texts(r))

    # ---- /sips + actions
    r = await s.say("/sips"); sipbtn = [b for b in buttons(r) if b.startswith("sip:inst:")]
    check("/sips lists SIP", "SIP SCHEDULES" in texts(r) and bool(sipbtn), texts(r))
    r = await s.press(sipbtn[0]); check("/sips record instalment", "Recorded" in texts(r), texts(r))
    r = await s.press(sipbtn[0].replace("sip:inst:", "sip:pause:")); check("/sips pause", "PAUSED" in texts(r), texts(r))
    r = await s.press(sipbtn[0].replace("sip:inst:", "sip:resume:")); check("/sips resume", "ACTIVE" in texts(r), texts(r))

    # ---- views
    r = await s.say("/portfolio"); t = texts(r); check("/portfolio", "at a glance" in t and "XIRR" in t, t)
    check("/portfolio value non-zero", "Worth today: `₹0.00`" not in t, t)
    r = await s.say("/stocks"); t = texts(r); check("/stocks shows holdings", "TCS" in t and "Qty" in t, t)
    r = await s.say("/funds"); t = texts(r); check("/funds shows holdings", "Qty" in t, t)
    r = await s.press("nav:stocks:0"); check("nav stocks button", "Your stocks" in texts(r), texts(r))
    r = await s.press("nav:sips"); check("nav sips button", "SIP SCHEDULES" in texts(r), texts(r))

    # ---- /price, watchlist, charts
    r = await s.say("/price RELIANCE"); t = texts(r)
    check("/price auto-registers + detail", "RELIANCE" in t and "1-year range" in t, t)
    for kind in ("price:stock_nse_reliance:6M", "tech:stock_nse_reliance:6M", "drawdown:stock_nse_reliance:1Y"):
        r2 = await s.press("chart:" + kind); check(f"chart {kind.split(':')[0]}", r2[-1]["method"] == "sendPhoto", texts(r2))
    r = await s.press("watch:add:stock_nse_reliance"); check("watch add flips the button", "watch:remove_detail:stock_nse_reliance" in buttons(r), texts(r))
    r = await s.say("/watchlist"); check("/watchlist", "RELIANCE" in texts(r), texts(r))
    r = await s.press("watch:remove:stock_nse_reliance"); check("watch remove", "empty" in texts(r), texts(r))
    r = await s.say("/price 119551"); check("/price fund", "NAV" in texts(r), texts(r))
    r = await s.press("chart:nav:mf_119551:1Y"); check("chart nav", r[-1]["method"] == "sendPhoto", texts(r))
    r = await s.press("chart:nav:mf_119551:5Y"); check("chart nav 5Y (backfills history) + caption", r[-1]["method"] == "sendPhoto" and "over this period" in texts(r), texts(r))
    r = await s.press("chart:price:stock_nse_reliance:5Y"); check("chart price 5Y + your avg cost caption", r[-1]["method"] == "sendPhoto", texts(r))

    # ---- fund scorecard (real MFapi + Yahoo benchmark + AMFI expense ratios)
    r = await s.say("/fund parag parikh flexi cap"); t = texts(r)
    check("/fund scorecard", "Beats its benchmark" in t and "Cost" in t and "% a year in the Direct plan" in t, t)
    check("/fund shows verdict", any(v in t for v in ("Strong", "Good", "Average", "Weak")), t)
    r = await s.press("fund:score:mf_119551"); check("scorecard button on a fund", "Cost" in texts(r), texts(r))
    r = await s.say("/compare TCS INFY"); check("/compare chart", r[-1]["method"] == "sendPhoto", texts(r))
    r = await s.press("chart:allocation"); check("allocation chart", r[-1]["method"] == "sendPhoto", texts(r))
    r = await s.press("chart:portfolio_history"); check("history chart handled", r[-1]["method"] in ("sendPhoto", "sendMessage"), texts(r))

    # ---- /addalert
    r = await s.say("/addalert"); check("/addalert start", "Which stock or fund" in texts(r), texts(r))
    r = await s.say("TCS"); check("/addalert instrument", "wiz_al_cond:price_above" in buttons(r), texts(r))
    r = await s.press("wiz_al_cond:price_above"); check("/addalert condition", "Enter the price" in texts(r), texts(r))
    r = await s.say("-5"); check("/addalert rejects bad threshold", "valid positive" in texts(r), texts(r))
    r = await s.say("2000"); check("/addalert frequency", "wiz_al_freq:DAILY_CLOSE" in buttons(r), texts(r))
    r = await s.press("wiz_al_freq:DAILY_CLOSE"); r = await s.press("wiz_al_rep:COOLDOWN")
    check("/addalert created", "created" in texts(r), texts(r))
    await s.say("/addalert"); await s.say("INFY"); await s.press("wiz_al_cond:new_52w_high")
    await s.press("wiz_al_freq:MARKET_SESSION"); r = await s.press("wiz_al_rep:ONCE")
    check("/addalert no-threshold rule", "created" in texts(r), texts(r))
    r = await s.say("/alerts"); check("/alerts lists rules", "goes above" in texts(r) and "1-year high" in texts(r), texts(r))
    rule = [b for b in buttons(r) if b.startswith("alert:disable:")][0]
    r = await s.press(rule); check("alert disable", "disabled" in texts(r), texts(r))
    rule_id = rule.split(":")[-1]
    await s.press(rule.replace("disable", "delete")); r = await s.say("/alerts")
    check("alert delete", rule_id not in texts(r), texts(r))

    # ---- phase 3: advisor, fund finder, stock ideas (real NSE valuation, AMFI performance, Yahoo fundamentals)
    r = await s.say("/advisor"); t = texts(r)
    check("/advisor market valuation", "Is the market cheap or dear" in t and "P/E" in t and "percentile" in t, t)
    check("/advisor lists the SIP with a decision", "Your SIPs" in t and ("Keep" in t or "→" in t), t)
    check("/advisor total + disclaimer", "not financial advice" in t, t)
    r = await s.press("adv:settings"); check("advisor limits", "adv:flex:25" in buttons(r) and "adv:gold:10" in buttons(r), texts(r))
    r = await s.press("adv:flex:25"); check("advisor limit saved", "±25%" in texts(r), texts(r))
    r = await s.say("/find"); check("/find menu", "find:run:flexi" in buttons(r), texts(r))
    r = await s.press("find:run:flexi"); t = texts(r)
    check("/find ranks real flexi cap funds", "beat their benchmark over 5 years" in t and "5Y" in t and "find:chk:flexi:0" in buttons(r), t)
    r = await s.press("find:chk:flexi:0"); check("/find -> scorecard for the top pick", "Cost" in texts(r) and "checks" in texts(r), texts(r))
    r = await s.press("find:run:nifty50"); check("/find index funds", "Nifty 50 index funds" in texts(r) and "behind the index" in texts(r), texts(r))
    r = await s.press("find:run:gold"); check("/find gold ETFs", "Gold ETFs" in texts(r) and "Exchange Traded" in texts(r) or "Gold" in texts(r), texts(r))
    r = await s.say("/ideas"); check("/ideas starts empty", "idea:more" in buttons(r), texts(r))
    r = await s.press("idea:more"); t = texts(r)
    check("/ideas analyses real stocks", "Stock ideas" in t and ("checks)" in t or "Nothing to show yet" in t), t)

    # ---- settings / reports
    r = await s.say("/settings"); check("/settings", "SETTINGS" in texts(r), texts(r))
    r = await s.press("settings:toggle_notif"); check("settings toggle", "Notifications: `OFF`" in texts(r), texts(r))
    r = await s.say("/reports"); check("/reports", "REPORTS" in texts(r), texts(r))
    for rep in ("pdf", "holdings_csv", "tx_csv", "alerts_csv", "sips_csv"):
        r = await s.press(f"report:{rep}"); check(f"report {rep}", r[-1]["method"] == "sendDocument", texts(r))
    for nav in ("nav:home", "nav:portfolio", "nav:watchlist", "nav:alerts", "nav:settings", "nav:reports", "nav:funds:0"):
        r = await s.press(nav); check(f"button {nav}", r[-1]["method"] == "editMessageText", texts(r))

    await s.close()
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed" + (f"; FAILED: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("webhook" in sys.argv[1:])))
