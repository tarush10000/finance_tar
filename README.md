# Investment Monitor

Personal investment monitoring system for **Indian stocks, mutual funds, and SIPs**, operated primarily through **Telegram** with a **Python + FastAPI** backend, **MongoDB Atlas** persistence, and **Vercel** serverless hosting support.

## Features
- **Telegram-first UI**: Slash commands (`/start`, `/portfolio`, `/stocks`, `/funds`, `/sips`, `/watchlist`, `/markets`, `/alerts`, `/reports`, `/add`, `/addsip`, `/addalert`, `/price`, `/compare`, `/settings`), inline keyboards, pagination, and guided wizards.
- **Stock Data (`0xramm/Indian-Stock-Market-API`)**: Uses [0xramm/Indian-Stock-Market-API](https://github.com/0xramm/Indian-Stock-Market-API) for live NSE/BSE quotes, batch quotes, and symbol search, paired with Yahoo Finance daily OHLCV history cached in MongoDB. (FYERS API v3 is also supported as an optional alternative.)
- **Mutual Fund Data (`MFapi.in` + `AMFI`)**: Free NAV history and scheme metadata with Direct/Regular and Growth/IDCW distinction.
- **MongoDB-first Historical Caching**: Incremental sync, missing-date detection via NSE trading calendar, bulk upserts, request deduplication, and `LIVE` / `LAST_CLOSE` / `STALE` / `UNAVAILABLE` freshness tracking.
- **Deterministic Financial Engine**: `Decimal`-based transaction ledger (with reversal records), weighted-average cost basis, partial sales, XIRR (Newton-Raphson + bisection), CAGR, rolling returns, SMA(20/50/100/200), Wilder RSI(14), MACD(12,26,9), annualized volatility, max drawdown, Sharpe & Sortino ratios.
- **Alert Engine & Automation**: State-machine alert evaluation with cooldown & re-arm logic, APScheduler IST jobs (for local/Docker), and Vercel Cron endpoints (`/api/v1/cron/*`) for serverless hosting.
- **Charts & Reports in Telegram**: Matplotlib PNG charts (`sendPhoto`) and CSV/PDF reports (`sendDocument`).

## Environment Configuration (`.env`)
Your Telegram bot token is already saved in `.env` (`telegram_api_key`). Fill in the remaining blank variables when ready:
- `MONGODB_URI`: Your MongoDB Atlas connection string.
- `INDIAN_STOCK_API_BASE_URL`: Base URL of your deployed `0xramm/Indian-Stock-Market-API` instance (e.g. `https://your-stock-api.vercel.app`).
- `ALLOWED_TELEGRAM_CHAT_IDS`: Optional comma-separated Telegram chat IDs to restrict bot access.
- `TELEGRAM_WEBHOOK_SECRET`: Optional random secret string for securing the Telegram webhook on Vercel.
- `CRON_SECRET`: Optional secret for Vercel Cron Jobs (`Authorization: Bearer <CRON_SECRET>`).
- `BACKEND_API_KEY`: Optional API key for FastAPI endpoints (`X-API-Key` header).

## Hosting on Vercel
This repository includes `api/index.py`, `vercel.json`, and root `requirements.txt` for one-step Vercel deployment:
1. Deploy `0xramm/Indian-Stock-Market-API` to Vercel (or Render) and copy its URL into `INDIAN_STOCK_API_BASE_URL`.
2. Create a free MongoDB Atlas cluster, allow network access (`0.0.0.0/0` for Vercel serverless), and copy the connection string into `MONGODB_URI`.
3. Import this repository into Vercel, add the environment variables from `.env`, and deploy.
4. Register your Telegram webhook once deployed:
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

# 3. Run automated tests
pytest -v
```

## Running with Docker
```bash
docker compose up --build -d
```
