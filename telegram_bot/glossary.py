"""Plain-English explanations of investing terms used by the bot."""

from typing import Dict, Tuple

# key -> (title, explanation)
TERMS: Dict[str, Tuple[str, str]] = {
    "invested": ("Invested amount", "The total money you've put in (after any money you took out by selling)."),
    "value": ("Current value", "What your holdings would be worth today at the latest price."),
    "pnl": ("Profit / Loss (P&L)", "Current value minus what you invested. Green = you're up, red = you're down. It is *unrealised* until you sell; *realised* means profit/loss you've already locked in by selling."),
    "return": ("Return %", "Profit or loss as a percentage of what you invested. Example: invest ₹1,000, now worth ₹1,100 → +10%."),
    "xirr": ("XIRR (yearly return)", "Your return converted to a 'per year' rate, taking into account *when* you put each amount in. It lets you compare with a bank FD or index. For recent investments it can look wild; ignore it for the first few months."),
    "nav": ("NAV", "Net Asset Value: the price of one unit of a mutual fund. It is updated once a day, after the market closes."),
    "sip": ("SIP", "Systematic Investment Plan: investing a fixed amount (say ₹5,000) in a fund every month automatically, instead of all at once."),
    "units": ("Units / Quantity", "Shares for a stock, or units for a mutual fund. Value = units × price."),
    "avg": ("Average cost", "The average price you paid per share/unit across all your purchases."),
    "etf": ("ETF", "Exchange Traded Fund: a basket of stocks (like the Nifty 50) that you buy and sell like a single share."),
    "week52": ("52-week high / low", "The highest and lowest price in the last year. It shows whether a price is near its peak or near its bottom."),
    "sma": ("SMA (moving average)", "The average closing price over the last N days (20, 50, 200). If the price is above its 200-day average, the long-term trend is usually up."),
    "rsi": ("RSI", "A 0–100 score of recent momentum. Above 70 = rallied a lot recently (may be 'overheated'). Below 30 = fell a lot (may be 'oversold'). It's a hint, not a prediction."),
    "drawdown": ("Drawdown", "How far a price has fallen from its previous peak. A -20% drawdown means it's 20% below its high."),
    "alert": ("Alert", "A rule like 'tell me when TCS goes above ₹4,000'. The bot checks for you and sends a message so you don't need to watch prices."),
    "freshness": ("Data status", "LIVE/DELAYED = recent price during market hours. LAST_CLOSE = yesterday/today's closing price (market is shut). STALE = couldn't refresh, showing older data."),
    "idcw": ("Growth vs IDCW", "Growth funds reinvest profits so the NAV keeps rising. IDCW funds pay out some profit periodically (and the NAV drops by that amount). Beginners usually choose Growth."),
    "direct": ("Direct vs Regular", "Direct plans have no distributor commission, so they have lower costs and higher returns than Regular plans of the same fund."),
}


def glossary_text() -> str:
    return "📚 *Investing terms, in plain English*\nTap a term to see what it means."
