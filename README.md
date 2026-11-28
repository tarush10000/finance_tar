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

## Zerodha import (optional)
Needs a Kite Connect app (paid, https://developers.kite.trade). Set `ZERODHA_API_KEY` / `ZERODHA_API_SECRET`, and set the app's redirect URL to anything you can copy from (e.g. `https://127.0.0.1/`).
1. In your Kite app settings set **Redirect URL** to `https://<YOUR_VERCEL_APP>.vercel.app/api/v1/zerodha/callback` (and set `BACKEND_BASE_URL` to `https://<YOUR_VERCEL_APP>.vercel.app`). `/zerodha` shows the exact URL.
2. `/zerodha` -> tap *Log in to Zerodha*. After you sign in, the callback page completes the login and the bot messages you. (Running locally without a public URL? Use a redirect like `https://127.0.0.1/`, then send the URL to `/zlogin <url>`.) Kite tokens expire daily, so repeat each day you want to sync.
3. `/zsync` imports demat holdings (stocks **and ETFs**) and mutual fund holdings. Differences vs. your ledger are recorded as adjusting `zerodha_sync` transactions so quantity and average cost match Zerodha. Holdings not in Zerodha are left alone.
Kite doesn't expose purchase dates, so imported positions are dated the sync day (XIRR for them is approximate).

## Notes
- On Vercel each webhook request is a fresh process, so wizard state (`/add`, `/addsip`, `/addalert`) is persisted in MongoDB (`ptb_state` collection). MongoDB must be configured for wizards to work on Vercel.
