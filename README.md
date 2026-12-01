# Investment Monitor

Personal investment monitoring system for **Indian stocks, mutual funds, and SIPs**, operated primarily through **Telegram** with a **Python + FastAPI** backend, **MongoDB Atlas** persistence, and **Vercel** serverless hosting support.

## Features
- **Telegram-first UI**: Slash commands (`/start`, `/portfolio`, `/stocks`, `/funds`, `/sips`, `/watchlist`, `/markets`, `/alerts`, `/reports`, `/add`, `/addsip`, `/addalert`, `/price`, `/compare`, `/settings`), inline keyboards, pagination, and guided wizards.
- **Stock Data (Yahoo Finance via `yfinance`)**: Live/delayed NSE/BSE quotes, daily OHLCV history (cached in MongoDB), ticker validation and company-name search — no separate stock API to deploy. (FYERS API v3 is an optional alternative: set `USE_FYERS=true`.)
- **Mutual Fund Data (`MFapi.in` + `AMFI`)**: Free NAV history and scheme metadata with Direct/Regular and Growth/IDCW distinction.
- **MongoDB-first Historical Caching**: Incremental sync, missing-date detection via NSE trading calendar, bulk upserts, request deduplication, and `LIVE` / `LAST_CLOSE` / `STALE` / `UNAVAILABLE` freshness tracking.
- **Deterministic Financial Engine**: `Decimal`-based transaction ledger (with reversal records), weighted-average cost basis, partial sales, XIRR (Newton-Raphson + bisection), CAGR, rolling returns, SMA(20/50/100/200), Wilder RSI(14), MACD(12,26,9), annualized volatility, max drawdown, Sharpe & Sortino ratios.
- **Alert Engine & Automation**: State-machine alert evaluation with cooldown & re-arm logic, APScheduler IST jobs (for local/Docker), and Vercel Cron endpoints (`/api/v1/cron/*`) for serverless hosting.
- **Charts & Reports in Telegram**: Matplotlib PNG charts (`sendPhoto`) and CSV/PDF reports (`sendDocument`).

## Environment Configuration (`.env`)
Your Telegram bot token is already saved in `.env` (`telegram_api_key`). Fill in the remaining blank variables when ready:
- `MONGODB_URI`: Your MongoDB Atlas connection string.
- `ALLOWED_TELEGRAM_CHAT_IDS`: Optional comma-separated Telegram chat IDs to restrict bot access.
- `TELEGRAM_WEBHOOK_SECRET`: Optional random secret string for securing the Telegram webhook on Vercel.
- `CRON_SECRET`: Optional secret for Vercel Cron Jobs (`Authorization: Bearer <CRON_SECRET>`).
- `BACKEND_API_KEY`: Optional API key for FastAPI endpoints (`X-API-Key` header).

## Hosting on Vercel
This repository includes `api/index.py`, `vercel.json`, and root `requirements.txt` for one-step Vercel deployment:
1. Create a free MongoDB Atlas cluster, allow network access (`0.0.0.0/0` for Vercel serverless), and copy the connection string into `MONGODB_URI`.
2. Import this repository into Vercel, add the environment variables from `.env`, and deploy.
3. Register your Telegram webhook once deployed:
   ```bash
   curl -X POST "https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{"url": "https://<YOUR_VERCEL_APP>.vercel.app/api/v1/telegram/webhook", "secret_token": "<TELEGRAM_WEBHOOK_SECRET>"}'
   ```

## Running Locally
```bash
# 1. Start the FastAPI backend + APScheduler
uvicorn backend.app.main:app --reload

# 2. Start the Telegram bot (in a separate terminal, long polling)
python -m telegram_bot.bot

# 3. Run automated tests (offline, fake providers)
pytest -v

# 4. Live end-to-end check of every bot command (real Yahoo Finance + MFapi, in-memory DB)
python scripts/e2e_bot_check.py            # long-polling style
python scripts/e2e_bot_check.py webhook    # Vercel style (fresh app per update)
```

## Running with Docker
```bash
docker compose up --build -d
```

## Is this fund any good? (`/fund`)
`/fund parag parikh flexi cap` (or the **🏅** button on any fund, or on a SIP) builds a plain-English scorecard from the fund's full NAV history. Each check is a yes / no / can't-tell with a one-line reason:
- **Track record** (3+ years), **Cost** (expense ratio from AMFI; judged on the plan you hold) and **Plan** (flags Regular vs Direct and the ₹ you'd save).
- **Beats its benchmark** over 5 years (3 if younger), **Consistent, not lucky** (share of rolling 3-year periods it beat the index), **Return for the risk taken** (Sharpe vs benchmark) and **Holds up in falling months** (downside capture).
- Index funds are judged on tracking error and cost instead. Overseas/FoF/debt funds only get cost and plan checks.

The headline (Strong / Good / Average / Weak) is based on the *performance* checks; a fund that trails its benchmark is capped at Average, and a card never says "Strong" if performance couldn't be judged. Benchmarks are NSE index ETFs from Yahoo (Nifty 50, Next 50, Midcap 100, Smallcap 250). Expense ratios come from AMFI's public TER data, downloaded one fund house at a time and cached in MongoDB for ~3 weeks. If a fund's name can't be matched exactly, the expense ratio is shown as "not found" rather than guessed. A screening aid, not advice.

## SIP advisor (`/advisor`)
Suggests, for each SIP, whether this month's amount should be a bit higher or lower than your **normal** amount. It never suggests stopping a SIP, moves in small steps, and ignores changes under 10%.
- **Normal amount.** The first time the advisor sees a SIP, its current amount becomes the normal one. Every suggestion is `normal × multiplier`, so advice never compounds. If you decide a new amount is your normal, tap *📌 … is my normal*.
- **Limits.** ⚙️ Limits sets how far it may move from normal: off, ±25%, ±50% (default) or ±75%.
- **Equity SIPs** use two signals: *valuation* (the P/E of the index that fund lives in, ranked against its own history: Nifty 50, Nifty 500, Midcap 150 or Smallcap 250) and *how far that index is below its 52-week high*. Cheap and fallen means a higher amount; expensive means lower. P/E history comes from NSE's daily indices file (monthly samples since 2016, stored in MongoDB) so percentiles need no manual data entry. Caveat: about 8-10 years of history, and 2020's earnings collapse distorts trailing P/E.
- **Gold SIPs** have no P/E, so the signal is drift from your gold target (default 10%, set in ⚙️ Limits).
- **Debt, hybrid and overseas funds** are not adjusted.
- A fund rated **Weak** by `/fund` is never topped up, however cheap the market looks.
- A **monthly check-in** is sent 1-4 days before each instalment (once per instalment) by the nightly job.

## Monthly plan (`/plan`)
A fixed monthly budget split into parts: Nifty 50 / large cap, flexi cap, midcap, smallcap, debt and gold. The first time, enter your own amounts or skip to use the default (₹25,000: 10,500 / 5,500 / 0 / 1,500 / 5,000 / 2,500). Any part can be edited later, and resetting to the default asks first.
- **The total never changes.** Each month the equity and gold parts are tilted by the same rules as `/advisor`; debt absorbs the difference (up to ±100% of itself at the default limit; with no debt part, the biggest part does). If debt can't absorb it all, the tilts are scaled back. Changes under 10% are ignored; amounts move in ₹100 steps.
- Each part shows what you currently run in SIPs there, so you can see the gap to your plan.
- Gold's target share is the gold part's share of your plan.

## Price rules in the advisor
- **At the high:** when an index is within 3% of its 52-week high, any increase is held back by one step (it never turns a buy into a sell).
- **Gold is only trimmed when its price is high.** If you're above your gold target but gold is mid-range, nothing is sold. Near the bottom of its 52-week range, the advisor leans towards buying instead, and says it is only pausing the trim. If gold's price can't be read, it won't suggest selling.

## Find a good fund (`/find`) and stock ideas (`/ideas`)
- `/find` ranks funds per type from AMFI's official performance feed: size, 3/5/10-year returns vs the fund's *official benchmark total-return index*, and the information ratio (how steady the edge was). Active funds must beat their benchmark over 5 years to appear. Index funds and gold ETFs are ranked by the gap to the index (cost plus tracking error), and index results are limited to funds you can run a monthly SIP in. Each pick has a button that opens its full `/fund` scorecard.
- `/ideas` screens the Nifty 100 on five fundamentals (return on equity, margin, profit growth, P/E, debt; debt is skipped for banks) and lists those passing at least four. It is a research list, not buy calls. Fundamentals are fetched from Yahoo in small chunks by the nightly job (or the *Analyse more* button), so the list fills in over a few nights.

## Automation (what runs when)
| What | How | When |
|---|---|---|
| **Market-hours check** (index drops, 52-week-high drawdown, big moves in your stocks/ETFs/gold) | External scheduler calls `GET /api/v1/cron/market-check` | Every 10-15 min, Mon-Fri (the endpoint itself exits outside 9:15-15:30 IST) |
| **Nightly update** (prices, NAVs, indicators, snapshot, alerts, daily summary) | Vercel cron `/api/v1/cron/nightly` | 23:00 IST Mon-Fri (AMFI NAVs are published ~9-11 pm) |
| **Weekly digest** | Vercel cron `/api/v1/cron/weekly-digest` | Sunday 09:00 IST |

### Setting up the 10-15 minute check (cron-job.org, free)
Vercel's free plan only runs daily crons, so use any external scheduler:
1. Create a job at https://cron-job.org with URL `https://<YOUR_VERCEL_APP>.vercel.app/api/v1/cron/market-check`.
2. Schedule: every 10 (or 15) minutes, Mon-Fri, 09:00-15:45 (time zone Asia/Kolkata).
3. Under *Advanced → Headers* add `Authorization: Bearer <CRON_SECRET>`. Set `CRON_SECRET` in Vercel to a long random value first (if it is blank the endpoint is open to anyone).
4. Test it once with `?force=true` appended to the URL (runs regardless of market hours).

Alerts are de-duplicated in MongoDB (`monitor_state`), so extra or repeated calls are harmless. Running locally with `python -m telegram_bot.bot` does this automatically every 10 minutes.

## Zerodha import (optional)
Needs a Kite Connect app (paid, https://developers.kite.trade). Set `ZERODHA_API_KEY` / `ZERODHA_API_SECRET`, and set the app's redirect URL to anything you can copy from (e.g. `https://127.0.0.1/`).
1. In your Kite app settings set **Redirect URL** to `https://<YOUR_VERCEL_APP>.vercel.app/api/v1/zerodha/callback` (and set `BACKEND_BASE_URL` to `https://<YOUR_VERCEL_APP>.vercel.app`). `/zerodha` shows the exact URL.
2. `/zerodha` -> tap *Log in to Zerodha*. After you sign in, the callback page completes the login and the bot messages you. (Running locally without a public URL? Use a redirect like `https://127.0.0.1/`, then send the URL to `/zlogin <url>`.) Kite tokens expire daily, so repeat each day you want to sync.
3. `/zsync` imports demat holdings (stocks **and ETFs**), mutual fund holdings **and your Coin SIPs** (amount, day, status, next instalment). Differences vs. your ledger are recorded as adjusting `zerodha_sync` transactions so quantity and average cost match Zerodha. Holdings not in Zerodha are left alone. Everything synced is put on the watchlist automatically. Imported SIPs show the fund's real value; changing or pausing them is done on Coin, then `/zsync` again.
Kite doesn't expose purchase dates, so imported positions are dated the sync day (XIRR for them is approximate).

## Notes
- On Vercel each webhook request is a fresh process, so wizard state (`/add`, `/addsip`, `/addalert`) is persisted in MongoDB (`ptb_state` collection). MongoDB must be configured for wizards to work on Vercel.
