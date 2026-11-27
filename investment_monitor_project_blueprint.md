# Investment Monitor --- Complete Project Blueprint

**Version:** 1.0\
**Scope:** Personal investment monitoring for Indian stocks, mutual
funds and SIPs\
**Primary interface:** Telegram bot\
**Backend:** Python + FastAPI\
**Database:** MongoDB Atlas\
**Core principle:** Deterministic financial calculations; AI is not
required.

------------------------------------------------------------------------

## 1. Project vision

Build a personal investment monitoring system that can be operated
almost entirely through Telegram. It will track Indian stocks, mutual
funds and SIPs; store historical data; calculate portfolio performance
and risk; monitor configurable conditions; and send alerts, reports and
charts directly in Telegram.

The application should minimize dependence on external websites.
Telegram is the main user interface. External services are used behind
the scenes only for market data, database hosting and application
hosting.

### Core objectives

1.  Maintain an accurate record of investments and transactions.
2.  Fetch market prices and mutual fund NAV data from free or
    high-free-limit sources.
3.  Store historical data in MongoDB Atlas and avoid repetitive API
    calls.
4.  Calculate returns, risk metrics, technical indicators and
    comparisons using documented formulas.
5.  Monitor user-defined rules and send actionable Telegram
    notifications.
6.  Show charts, tables, summaries and downloadable reports inside
    Telegram.
7.  Keep the system auditable, recoverable and independent of AI.

### In scope for version 1

-   Indian listed stocks.
-   Indian mutual funds.
-   SIP schedules and instalments.
-   Manual transaction entry and statement import as later input
    methods.
-   Watchlists.
-   Historical price and NAV tracking.
-   Portfolio valuation and returns.
-   Technical and risk indicators.
-   Telegram commands, inline keyboards, alerts, charts and daily
    reports.

### Out of scope initially

-   Automated buying or selling.
-   Broker order execution.
-   Paid data subscriptions.
-   AI-dependent calculations or recommendations.
-   Public multi-user financial advisory service.
-   Futures, options and complex derivatives.

The system is a personal research and monitoring tool, not a substitute
for a registered investment adviser. It should present calculations,
conditions, assumptions and risks rather than pretending that a formula
guarantees a buy or sell decision.

------------------------------------------------------------------------

## 2. Telegram-first product experience

Telegram should be the primary and, where practical, only user-facing
interface. A separate web dashboard is **not required for the first
release**.

The bot should support:

-   Slash commands.
-   Inline keyboards below messages.
-   Paginated lists.
-   Callback buttons for actions.
-   Form-like conversations for adding transactions and configuring
    alerts.
-   Charts sent as images.
-   CSV and PDF reports sent as documents.
-   Scheduled notifications and daily summaries.
-   A persistent command menu.
-   Clear messages when data is delayed, stale or unavailable.

### 2.1 Main bot menu

Configure Telegram's command menu with:

  Command        What it does
  -------------- --------------------------------------------------
  `/start`       Initialize the bot and show the main menu
  `/help`        Show commands and usage
  `/home`        Return to the main menu
  `/portfolio`   Portfolio overview
  `/stocks`      Stock holdings
  `/funds`       Mutual fund holdings
  `/sips`        SIP overview and schedule
  `/watchlist`   Watched stocks and funds
  `/markets`     Market summary and indices, if data is available
  `/alerts`      View and manage alert rules
  `/reports`     Generate or retrieve reports
  `/add`         Guided flow to add an investment or transaction
  `/compare`     Compare selected stocks or funds
  `/settings`    Notification and display preferences

Use inline keyboards so users do not need to remember every command. For
example, `/home` can show:

-   Portfolio
-   Stocks
-   Mutual Funds
-   SIPs
-   Watchlist
-   Alerts
-   Reports
-   Add Transaction
-   Settings

### 2.2 Portfolio screen in Telegram

The `/portfolio` response should be a concise message with an inline
keyboard.

Example (illustrative figures):

``` text
YOUR PORTFOLIO
As of: 27 Nov 2026, 3:45 PM IST
Data status: Last market close

Current value       ₹8,42,500
Net invested        ₹7,50,000
Unrealized P&L      +₹92,500
Return              +12.33%
Portfolio XIRR      14.08%

Allocation
Stocks              45%
Mutual funds        55%

Today's change      -0.82%

[Stocks] [Mutual Funds]
[SIPs]   [Allocation Chart]
[Performance Chart]
[Refresh] [Reports]
```

The message must distinguish: - Current market value from last available
close. - Unrealized from realized profit/loss. - Absolute return from
annualized XIRR. - A calculated value from an estimate. - Fresh data
from stale or delayed data.

### 2.3 Stock list and stock detail

`/stocks` should return a paginated list. Each stock can have an inline
button that opens a detail message.

Example:

``` text
STOCK HOLDINGS

RELIANCE
Qty: 10 | Avg cost: ₹1,320
LTP: ₹1,470 | P&L: +₹1,500 (+11.36%)

TCS
Qty: 4 | Avg cost: ₹3,850
LTP: ₹3,720 | P&L: -₹520 (-3.38%)

[RELIANCE] [TCS]
[Previous] [Next]
[Watchlist] [Portfolio]
```

A stock detail view should show: - Latest available quote and
timestamp. - Day change. - Quantity, average cost and market value, if
held. - Unrealized P&L. - 52-week high/low and distance from those
levels. - 20/50/100/200-day moving averages. - RSI and MACD. - Selected
period returns. - Active alerts. - A price chart.

Inline actions: - `1D`, `1W`, `1M`, `3M`, `6M`, `1Y`, `5Y`, `MAX` -
`Price Chart` - `Technical Chart` - `Add Alert` - `Remove Alert` -
`Add Transaction` - `Back`

Do not claim intraday data is real-time unless the provider actually
supplies permitted real-time data.

### 2.4 Mutual fund screen and fund detail

`/funds` should list owned schemes, units, invested value, current
value, P&L and XIRR.

A fund detail message should show: - Exact scheme name and scheme
code. - AMC, category, plan and option. - Latest NAV and NAV date. -
Units held. - Invested amount and current value. - Absolute return and
XIRR. - 1Y/3Y/5Y returns, where sufficient history exists. - Rolling
return summary. - Volatility and maximum drawdown. - Benchmark
comparison, if benchmark data exists. - Expense ratio and portfolio
information only when sourced reliably. - NAV history chart. - SIP
history and transactions.

Inline actions: - `NAV Chart` - `Returns` - `Risk Metrics` -
`SIP History` - `Compare` - `Add Transaction` - `Back`

A mutual fund NAV is generally a once-daily published value, not an
intraday quote. The bot must communicate this clearly.

### 2.5 SIP screen

`/sips` should show: - Active, paused and cancelled SIPs. - Scheme
name. - Instalment amount and frequency. - Scheduled date. - Start date
and end date, if any. - Instalments recorded, missed or pending. - Total
contributed. - Units accumulated. - Current value. - SIP XIRR.

Inline actions: - `SIP Details` - `Record Instalment` - `Pause` -
`Resume` - `Cancel` - `SIP Projection` - `SIP History`

A scheduled instalment is not proof that money was actually debited or
units were allotted. Keep scheduled, paid and allotted states separate.

### 2.6 Watchlist

`/watchlist` should show assets that are monitored but not owned. It
must not affect portfolio value or returns.

Each watchlist item can show: - Latest available price/NAV. - Day or
latest-period movement. - Distance from 52-week high. - Selected
technical indicators. - Active alert count.

Inline actions: - `View` - `Add Alert` - `Move to Holdings` - `Remove`

### 2.7 Telegram charts

Charts should be generated by the backend and sent using Telegram's
`sendPhoto` method. Use Matplotlib (or another server-side plotting
library) to render PNG charts. Do not require users to open a charting
website.

Recommended chart types:

1.  **Portfolio value history:** daily portfolio valuation.
2.  **Portfolio performance:** portfolio versus selected benchmark.
3.  **Asset allocation:** pie/donut chart for stocks and funds, with
    optional sector/category breakdown.
4.  **Stock price chart:** OHLC candlesticks where supported, or
    close-price line chart.
5.  **Moving average chart:** close price with 20/50/200-day averages.
6.  **RSI chart:** RSI(14) with configured reference levels.
7.  **Mutual fund NAV chart:** NAV history.
8.  **Fund comparison chart:** normalized growth of ₹100 or indexed
    performance.
9.  **SIP contribution versus value:** cumulative contributions and
    current value over time.
10. **Drawdown chart:** portfolio or asset drawdown from previous peak.

Every chart should include: - Asset name and symbol/scheme code. -
Period and date range. - Currency/units. - Data timestamp. - Source or
data status where relevant. - Legend and readable axis labels. - A note
when data is delayed, incomplete or adjusted.

Telegram image dimensions should be readable on mobile. Avoid overly
dense charts. For detailed datasets, send a CSV file as well.

### 2.8 Reports and files inside Telegram

The bot should be able to send: - Daily portfolio summary as a
message. - Weekly performance report as PDF. - Transaction history as
CSV. - Holdings statement as CSV. - Stock/fund comparison as a chart
plus concise explanation. - Alert history as CSV. - SIP schedule as a
document.

Use Telegram `sendDocument` for CSV/PDF. The user should not need to
visit a separate report website.

### 2.9 Guided input flows

For adding transactions, use a conversational wizard:

``` text
What do you want to add?
[Stock] [Mutual Fund]

Select instrument:
[Search result 1]
[Search result 2]
[Search manually]

Transaction type:
[Buy] [Sell] [Dividend]

Quantity / units:
[User enters value]

Price / NAV:
[User enters value]

Date:
[Choose or enter date]

Charges:
[Enter amount] [Skip]

Review:
Instrument: ...
Type: BUY
Units: ...
Price: ...
Date: ...
Total: ...

[Confirm] [Cancel]
```

The bot must validate values and show a confirmation before writing a
financial transaction. It should support correction/reversal records
rather than silently erasing history.

### 2.10 Alert configuration in Telegram

Use a guided alert wizard:

``` text
Choose an asset:
[Search stock or fund]

Choose condition:
[Price above]
[Price below]
[Daily rise]
[Daily fall]
[New 52-week high]
[Drawdown from peak]
[RSI threshold]
[Moving average crossover]
[Fund underperformance]

Set threshold:
[User enters value]

Frequency:
[Market session] [Daily close]

Repeat:
[Once] [Cooldown]

Review:
[Confirm] [Cancel]
```

Alert messages should have inline buttons: - `View Asset` -
`View Chart` - `Snooze` - `Disable Rule` - `Edit Rule`

Do not send a message repeatedly while a condition remains true.
Implement trigger state, cooldown and re-arm logic.

------------------------------------------------------------------------

## 3. Technology stack

  -----------------------------------------------------------------------
  Layer                   Technology              Responsibility
  ----------------------- ----------------------- -----------------------
  Backend                 Python + FastAPI        Application logic and
                                                  API

  Database                MongoDB Atlas           Persistent financial
                                                  records

  Data processing         Pandas + NumPy          Numerical analysis

  Technical indicators    Tested custom formulas; Indicators
                          optionally pandas-ta    

  Stock data              FYERS API initially     Indian stock prices

  Mutual fund data        MFapi.in + AMFI         NAV and scheme
                          reference data          information

  Scheduling              APScheduler initially   Periodic jobs

  Telegram                python-telegram-bot     Bot commands and
                                                  interactions

  Charts                  Matplotlib              PNG charts sent in
                                                  Telegram

  Reports                 ReportLab / Python CSV  PDF and CSV reports
                          tools                   

  Frontend                Not required for v1     Telegram is the main UI

  Deployment              Docker + Docker Compose Hosting

  Testing                 Pytest                  Unit and integration
                                                  tests
  -----------------------------------------------------------------------

### AI policy

No AI is required for: - Portfolio valuation. - Returns and XIRR. - SIP
calculations. - Technical indicators. - Risk metrics. - Comparisons. -
Alert evaluation. - Charts and reports.

An optional AI assistant may be considered later for summarizing sourced
news or explaining already-calculated metrics. It must not replace
formulas, fabricate data or silently make investment decisions.

------------------------------------------------------------------------

## 4. Data providers

### 4.1 Indian stocks

**Initial provider to evaluate: FYERS Standard API**

Documentation: https://myapi.fyers.in/docsv3

Required data: - Instrument master and symbols. - Quotes. - Historical
OHLCV. - Daily close. - Volume. - Adjusted prices or corporate-action
information where available.

Potential alternatives: - Upstox:
https://upstox.com/developer/api-documentation/ - Angel One SmartAPI:
https://smartapi.angelone.in/

Provider quotas, eligibility, authentication, historical limits and data
licensing must be checked against current terms before implementation.
Free API access does not automatically mean unrestricted storage or
redistribution rights.

### 4.2 Mutual funds

**Initial provider: MFapi.in**

Documentation: https://www.mfapi.in/docs/

Use for: - Scheme search. - Scheme code. - NAV history. - Latest
available NAV. - Scheme metadata, where available.

**Reference source: AMFI**

Website: https://www.amfiindia.com/

Use AMFI-published data as a reference for validation and scheme
information. Store scheme identifiers and distinguish Direct/Regular and
Growth/IDCW plans.

### 4.3 Provider abstraction

All providers should implement a common interface. Application services
should not depend on provider-specific response formats.

``` python
class MarketDataProvider:
    def get_quote(self, instrument):
        raise NotImplementedError

    def get_historical(self, instrument, start, end):
        raise NotImplementedError

    def get_instruments(self):
        raise NotImplementedError
```

Create separate adapters for each provider. Normalize all responses into
internal schemas before storage.

------------------------------------------------------------------------

## 5. MongoDB Atlas database design

MongoDB Atlas is the persistent source of truth. Historical data should
not be treated as disposable cache.

### Collections

  -----------------------------------------------------------------------
  Collection                          Contents
  ----------------------------------- -----------------------------------
  `instruments`                       Stock and mutual fund master
                                      records

  `daily_prices`                      Historical stock OHLCV

  `fund_nav`                          Historical mutual fund NAV

  `fundamentals`                      Company financial information

  `transactions`                      Buys, sells, SIP allotments,
                                      dividends, charges

  `holdings`                          Derived current positions

  `sip_schedules`                     SIP instructions and schedules

  `watchlists`                        Monitored but unowned assets

  `indicators`                        Calculated technical indicators

  `portfolio_snapshots`               Daily historical portfolio
                                      valuations

  `alert_rules`                       User-defined rules

  `alert_events`                      Triggered alert records

  `sync_metadata`                     Data provider sync state

  `calculation_metadata`              Formula versions and calculation
                                      state

  `bot_state`                         Telegram conversation/wizard state,
                                      if persistence is needed
  -----------------------------------------------------------------------

### Instrument example

``` json
{
  "_id": "stock_nse_reliance",
  "type": "stock",
  "symbol": "RELIANCE",
  "exchange": "NSE",
  "company_name": "Reliance Industries",
  "currency": "INR",
  "provider_symbols": {
    "fyers": "NSE:RELIANCE-EQ"
  },
  "active": true
}
```

### Daily price example

``` json
{
  "instrument_id": "stock_nse_reliance",
  "date": "2026-11-27",
  "open": 1450.0,
  "high": 1480.0,
  "low": 1440.0,
  "close": 1470.0,
  "volume": 1250000,
  "adjusted_close": 1470.0,
  "source": "fyers",
  "retrieved_at": "2026-11-27T16:00:00+05:30"
}
```

### NAV example

``` json
{
  "instrument_id": "mf_119551",
  "date": "2026-11-27",
  "nav": 117.647,
  "source": "mfapi",
  "retrieved_at": "2026-11-27T20:00:00+05:30"
}
```

### Transaction example

``` json
{
  "instrument_id": "mf_119551",
  "transaction_type": "BUY",
  "date": "2026-11-05",
  "amount": 5000,
  "units": 42.5,
  "nav": 117.647,
  "charges": 0,
  "source": "manual",
  "notes": "Monthly SIP"
}
```

The examples are illustrative. Use Decimal128 or integer minor currency
units for financial amounts where appropriate; do not rely on binary
floating-point for money accounting.

### Indexes

Create: - Unique instrument identifier. - Unique `(instrument_id, date)`
for daily prices. - Unique `(instrument_id, date)` for NAV. -
Transaction indexes by instrument and transaction date. - Alert indexes
by active status and instrument. - Snapshot indexes by date. - Unique
provider sync keys where appropriate.

Do not add TTL expiry to historical prices, NAV or transactions.

Transactions should be treated as an auditable ledger. Corrections
should use reversal/amendment records, not silent deletion.

------------------------------------------------------------------------

## 6. Data ingestion and intelligent caching

All consumers must use one central data service.

The portfolio, watchlist, alert engine and chart generator should not
each call external providers independently.

### Retrieval workflow

1.  Receive request for an instrument and date range.
2.  Check MongoDB for existing records.
3.  Determine which dates are missing or stale.
4.  Check the market calendar.
5.  Fetch only required data from a permitted provider.
6.  Validate the response.
7.  Bulk upsert valid records.
8.  Update synchronization metadata.
9.  Return normalized data from the database.

### Key optimizations

**Historical caching** - Download history on first registration. -
Persist it in MongoDB. - Fetch only missing dates on later syncs. -
Reuse the same history across holdings, watchlists and charts.

**Request deduplication** - Coalesce simultaneous requests for the same
instrument and period. - Share one in-flight fetch result.

**Batching** - Fetch multiple symbols in one provider request where
supported. - Use MongoDB bulk writes.

**Rate limiting** - Centralize quota management per provider. - Track
requests per minute/day. - Reserve quota for essential updates. - Back
off on rate-limit responses.

**Local cache** - Use short-lived in-memory cache for frequently
requested quotes and dashboard/bot responses. - MongoDB remains the
persistent source of truth. - Redis is not required initially.

**Data freshness** - Store market timestamp, retrieval timestamp, source
and freshness state. - Never present an old close as a live quote. -
Display `LIVE`, `DELAYED`, `LAST CLOSE` or `STALE` as appropriate.

**Data validation** - High \>= Low. - Open and Close within the day's
range. - Prices and NAV positive. - Volume non-negative. - Detect
duplicate dates. - Flag suspicious changes for review. - Preserve raw
source data and adjusted data separately where possible.

**Corporate actions** - Account for splits, bonuses, dividends and other
relevant actions. - Do not interpret a split-related price adjustment as
a genuine market crash. - Preserve raw and adjusted price series with
clear definitions.

------------------------------------------------------------------------

## 7. Financial calculation engine

Every metric must have a documented formula, defined inputs, handling of
missing data, unit tests and a calculation version.

### 7.1 Portfolio calculations

-   Invested capital.
-   Current market value.
-   Unrealized P&L.
-   Realized P&L.
-   Absolute return.
-   CAGR for appropriate single-investment periods.
-   XIRR for dated cash flows.
-   Asset allocation.
-   Maximum drawdown.
-   Portfolio benchmark comparison.

Do not calculate annualized portfolio return by dividing simple profit
percentage by years. Use XIRR for irregular cash flows.

Cost basis must account for partial sales and the chosen accounting
method. Dividends, charges and taxes should be represented explicitly.

### 7.2 SIP calculations

For each instalment:

`Units = Investment Amount / Applicable NAV`

Total units:

`Total Units = Sum of all allotted units`

Current value:

`Current Value = Total Units × Latest NAV`

Track: - SIP amount and frequency. - Scheduled date. - Actual debit
date. - Allotment date. - NAV. - Units. - Missed, pending and completed
instalments. - Pause/resume/cancel events. - Step-up SIPs. - Total
contributions. - Current value. - SIP XIRR.

A scheduled instalment is not proof of payment or allotment. Track those
states separately.

### 7.3 Mutual fund analysis

Calculate: - 1Y, 3Y, 5Y and 10Y returns where data permits. - CAGR. -
Rolling returns. - Standard deviation. - Sharpe ratio. - Sortino
ratio. - Maximum drawdown. - Benchmark excess returns. - Expense ratio
when sourced. - Portfolio overlap when underlying holdings are
available.

Use consistent return frequency, annualization and benchmark periods.

Sharpe ratio:

`Sharpe = (Portfolio Return - Risk-free Return) / Standard Deviation`

The risk-free rate and annualization convention must be documented.

### 7.4 Stock analysis

Calculate: - 1M, 3M, 6M, 1Y, 3Y and 5Y returns. - 20/50/100/200-day
moving averages. - RSI(14). - MACD(12,26,9). - Historical volatility. -
Maximum drawdown. - 52-week high/low. - All-time high/low based on
available, correctly adjusted history. - Fundamental ratios only when
sourced from reliable financial statements.

### 7.5 Indicator formulas

Simple moving average:

`SMA(n) = Sum of the last n prices / n`

EMA:

`EMA(t) = alpha * Price(t) + (1-alpha) * EMA(t-1)`

`alpha = 2 / (n+1)`

RSI:

`RSI = 100 - 100/(1+RS)`

Use Wilder smoothing for conventional RSI(14).

MACD:

`MACD = EMA(12) - EMA(26)`

Signal line is the 9-period EMA of MACD.

### 7.6 Calculation testing

Use Pytest and fixed reference datasets.

Test: - XIRR against independently validated results. - SIP units and
dates. - Partial sales and remaining cost basis. - Dividends and
charges. - Stock splits and bonuses. - Moving averages. - RSI edge
cases. - MACD initialization. - Volatility and drawdown. - Missing
market sessions. - Mutual fund plan distinctions.

Recompute indicators periodically from full source history to verify
incremental calculations.

------------------------------------------------------------------------

## 8. Alert engine

Alert rules should be stored in MongoDB and evaluated by a dedicated
service.

### Stock alert types

-   Price above/below a threshold.
-   Daily rise/fall.
-   New 52-week high/low.
-   Near 52-week high/low.
-   Drawdown from a tracked peak.
-   Moving average crossover.
-   RSI threshold crossing.
-   Volume anomaly.

### Mutual fund alert types

-   NAV movement threshold.
-   Benchmark underperformance.
-   Rolling-return deterioration.
-   Configured moving-average condition.
-   New NAV available.
-   Expense ratio change, if sourced reliably.
-   SIP instalment missing or not recorded.

### Alert rule example

``` json
{
  "instrument_id": "stock_nse_reliance",
  "rule_type": "drawdown_from_peak",
  "threshold_percent": 5,
  "active": true,
  "cooldown_hours": 24,
  "last_triggered_at": null
}
```

### Alert state machine

Track: - Rule active/inactive. - Last evaluated value. - Last triggered
value. - Trigger time. - Cooldown. - Re-arm condition. - Delivery state.

A rule should not send repeated notifications every time a value remains
beyond its threshold. Define crossing, persistence and re-arm behavior
explicitly.

A new high or RSI threshold is an observation, not a guaranteed
investment signal.

------------------------------------------------------------------------

## 9. Telegram bot implementation details

### 9.1 Bot architecture

Use `python-telegram-bot` with: - Command handlers. - Callback query
handlers. - Conversation handlers for guided input. - Inline
keyboards. - Persistent state only where necessary. - Scheduled message
delivery. - Error handlers and delivery retries.

The bot should call backend service functions or authenticated internal
APIs. It must not contain duplicate financial calculation logic.

### 9.2 Telegram UI flows

Implement these flows:

1.  Home menu.
2.  Portfolio summary.
3.  Stock list and stock details.
4.  Mutual fund list and fund details.
5.  SIP list and SIP details.
6.  Watchlist.
7.  Add transaction wizard.
8.  Add SIP wizard.
9.  Create/edit alert wizard.
10. Compare assets.
11. Generate chart.
12. Generate CSV/PDF report.
13. Settings and notification preferences.

### 9.3 Telegram chart delivery

Generate charts on the server and send them as Telegram photos.

Use: - Matplotlib for plots. - `sendPhoto` for PNG charts. -
`sendDocument` for CSV and PDF. - Captions for date range, asset and
data freshness. - Inline buttons for alternate periods and chart types.

Example interaction:

``` text
User: /price RELIANCE

Bot:
RELIANCE — NSE
Last close: ₹1,470
Date: 27 Nov 2026
Day change: -0.82%
52-week high: ₹1,590
Distance from high: -7.55%

[1M Chart] [6M Chart] [1Y Chart]
[Technical] [Add Alert]
```

When the user presses `6M Chart`, the bot sends a chart image in the
chat.

Do not send a URL to an external charting website.

### 9.4 Telegram reports

Support: - Daily portfolio summary. - Weekly portfolio PDF. - Holdings
CSV. - Transaction CSV. - SIP schedule. - Alert history. - Fund
comparison. - Stock comparison.

The report should be generated from stored data and calculations, not
from AI.

### 9.5 Telegram delivery reliability

-   Store an alert event before attempting delivery.
-   Record Telegram message ID after successful delivery.
-   Retry temporary failures with bounded backoff.
-   Avoid duplicate delivery after process restart.
-   Handle blocked bot/user and invalid chat IDs.
-   Keep a delivery status and error reason.

Telegram bots cannot initiate a private conversation until the user has
started the bot. The user must run `/start` first.

### 9.6 Telegram-only versus Telegram Mini App

Version 1 should use normal Telegram messages, inline keyboards, images
and documents. This avoids maintaining a separate website.

A Telegram Mini App can be considered later if richer interactive
charts, large tables or complex editing become awkward in messages. It
is still a web application hosted by us and opened inside Telegram; it
is not necessary for the initial release.

------------------------------------------------------------------------

## 10. Scheduler and automation

Use APScheduler initially.

### Suggested schedule (IST)

  -----------------------------------------------------------------------
  Job                                 Schedule
  ----------------------------------- -----------------------------------
  Market calendar check               Before market open

  Watchlist preparation               Before market open

  Selected quote updates              During market hours, subject to
                                      provider quota

  Daily OHLC sync                     After market close

  NAV sync                            Once daily after NAV publication

  Technical indicator updates         After price sync

  Alert evaluation                    After relevant data updates

  Portfolio snapshot                  After valuation

  Daily Telegram report               Evening

  Historical gap check                Weekly

  Scheme metadata check               Weekly or on demand

  Fundamentals refresh                Quarterly/event-driven
  -----------------------------------------------------------------------

Use an official trading calendar and handle holidays and special
sessions. Do not assume every weekday is a trading day.

Each job must have: - Unique job ID. - Last execution time. - Status. -
Retry policy. - Error details. - Execution duration. - Lock/lease to
prevent duplicate execution across multiple workers.

------------------------------------------------------------------------

## 11. Performance and reliability optimizations

  Optimization             Implementation
  ------------------------ -----------------------------------
  Historical caching       Persist data in MongoDB
  Incremental sync         Fetch missing dates only
  Bulk writes              MongoDB bulk upserts
  Request deduplication    Share concurrent fetches
  Quote batching           Request multiple symbols together
  Rate limiting            Provider-specific quota manager
  Local cache              Short-lived in-memory cache
  Incremental indicators   Update from new observations
  Periodic recalculation   Validate incremental results
  Active alert filtering   Evaluate only relevant rules
  Portfolio snapshots      Avoid rebuilding old valuations
  Calculation versioning   Recompute when formulas change
  Provider fallback        Only where terms permit
  Holiday awareness        Avoid unnecessary requests
  Backfill manager         Controlled historical recovery

Do not introduce Redis, Kafka, Celery or Kubernetes at the beginning.
Add infrastructure only when measurements show a real need.

### Data freshness states

Every market data response should be marked: - `LIVE` - `DELAYED` -
`LAST_CLOSE` - `STALE` - `UNAVAILABLE`

Never silently substitute stale data for a current quote.

------------------------------------------------------------------------

## 12. Security, deployment and backups

### Security

-   Store credentials in environment variables.
-   Never commit tokens or API keys.
-   Restrict MongoDB network access.
-   Use least-privilege database credentials.
-   Protect internal backend endpoints.
-   Keep broker tokens on the backend.
-   Validate and authorize Telegram chat IDs.
-   Require confirmation before recording financial transactions.
-   Use HTTPS for any exposed API.
-   Do not log secrets or sensitive account data.

### Deployment

Initial deployment: - MongoDB Atlas as managed database. - Python
backend in Docker on Tar Cloud. - Telegram bot process in Docker. -
APScheduler within the backend initially. - No frontend container
required for version 1. - Reverse proxy only if an external HTTPS
endpoint is needed for webhooks or APIs.

Telegram long polling can be used initially to avoid requiring a public
webhook endpoint. Ensure only one polling process uses the bot token at
a time.

### Backups

-   Verify Atlas backup capability for the chosen tier.
-   Export periodic database backups.
-   Keep an independent transaction export.
-   Test restoration.
-   Document recovery steps.

MongoDB Atlas free-tier storage, throughput and backup capabilities must
be checked before deployment. Do not assume the free tier is unlimited.

------------------------------------------------------------------------

## 13. Repository structure

``` text
investment-monitor/
│
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── api/
│   │   ├── database/
│   │   │   ├── connection.py
│   │   │   ├── indexes.py
│   │   │   └── repositories/
│   │   ├── models/
│   │   ├── services/
│   │   ├── calculations/
│   │   ├── data_sources/
│   │   ├── ingestion/
│   │   ├── cache/
│   │   ├── alerts/
│   │   ├── scheduler/
│   │   └── utils/
│   ├── requirements.txt
│   └── Dockerfile
│
├── telegram_bot/
│   ├── bot.py
│   ├── handlers/
│   ├── conversations/
│   ├── keyboards/
│   ├── charts/
│   ├── reports/
│   └── notifications/
│
├── scripts/
│   ├── initial_backfill.py
│   ├── import_transactions.py
│   ├── validate_data.py
│   └── backup.py
│
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
│
├── docs/
│   ├── architecture.md
│   ├── database-schema.md
│   ├── formulas.md
│   ├── data-providers.md
│   ├── telegram-bot.md
│   └── deployment.md
│
├── docker-compose.yml
├── .env.example
├── .gitignore
└── README.md
```

------------------------------------------------------------------------

## 14. Step-by-step implementation roadmap

### Phase 0 --- Project setup

1.  Create GitHub repository.
2.  Set up Python environment.
3.  Configure FastAPI.
4.  Create MongoDB Atlas cluster and database user.
5.  Configure environment variables.
6.  Create Docker configuration.
7.  Create basic health endpoint.

**Deliverable:** Backend starts and connects securely to MongoDB.

### Phase 1 --- Database foundation

1.  Create instrument schema.
2.  Create historical price schema.
3.  Create NAV schema.
4.  Create transaction schema.
5.  Create SIP schedule schema.
6.  Create watchlist and holdings schemas.
7.  Create alert schemas.
8.  Create indexes.
9.  Implement repository layer.

**Deliverable:** Database can store and retrieve normalized investment
records.

### Phase 2 --- Data providers

1.  Register FYERS API access.
2.  Implement stock adapter.
3.  Implement MFapi adapter.
4.  Integrate AMFI reference data.
5.  Normalize provider responses.
6.  Validate data.
7.  Implement retries and rate limiting.

**Deliverable:** Both stock and mutual fund data can be retrieved.

### Phase 3 --- Historical data engine

1.  Implement initial backfill.
2.  Implement incremental sync.
3.  Detect missing dates.
4.  Implement bulk upserts.
5.  Store sync metadata.
6.  Implement request deduplication.
7.  Test API failure recovery.

**Deliverable:** Historical data is downloaded once and reused from
MongoDB.

### Phase 4 --- Investment management

1.  Implement stock buy/sell transactions.
2.  Implement mutual fund transactions.
3.  Implement SIP schedules.
4.  Implement allotment recording.
5.  Implement partial sales and redemptions.
6.  Implement holdings calculations.
7.  Implement dividends and charges.
8.  Add transaction import/export.

**Deliverable:** Accurate investment ledger and current positions.

### Phase 5 --- Financial calculations

1.  Implement portfolio valuation.
2.  Implement absolute returns and CAGR.
3.  Implement XIRR.
4.  Implement SIP calculations.
5.  Implement moving averages.
6.  Implement RSI and MACD.
7.  Implement volatility and drawdown.
8.  Implement mutual fund comparisons.
9.  Add automated tests.

**Deliverable:** Tested and reproducible financial metrics.

### Phase 6 --- Telegram bot foundation

1.  Create bot with BotFather.
2.  Implement `/start`, `/help` and `/home`.
3.  Build inline main menu.
4.  Implement portfolio screen.
5.  Implement stock and fund lists.
6.  Implement paginated detail views.
7.  Implement callback handlers.
8.  Implement guided transaction entry.

**Deliverable:** Investments can be managed and viewed in Telegram.

### Phase 7 --- Charts and reports in Telegram

1.  Implement portfolio history chart.
2.  Implement stock price chart.
3.  Implement technical indicator charts.
4.  Implement mutual fund NAV chart.
5.  Implement allocation chart.
6.  Implement SIP contribution/value chart.
7.  Implement PDF reports.
8.  Implement CSV exports.
9.  Send images and documents through Telegram.

**Deliverable:** No separate charting or reporting website is needed.

### Phase 8 --- Alerts and automation

1.  Implement alert rules.
2.  Implement peak and drawdown tracking.
3.  Implement indicator conditions.
4.  Implement alert state machine.
5.  Implement cooldown and deduplication.
6.  Implement Telegram delivery and retries.
7.  Implement scheduler.
8.  Implement daily summary.

**Deliverable:** Automated monitoring and Telegram notifications.

### Phase 9 --- Deployment and reliability

1.  Dockerize backend and bot.
2.  Deploy on Tar Cloud.
3.  Configure environment secrets.
4.  Configure persistent logs.
5.  Configure database backups.
6.  Add health checks.
7.  Test restart recovery.
8.  Test provider failure recovery.
9.  Test backup restoration.

**Deliverable:** Reliable, continuously running personal system.

### Phase 10 --- Advanced features

1.  Fund overlap analysis.
2.  Fundamental stock analysis.
3.  Corporate announcement monitoring.
4.  Stock screening.
5.  What-if investment simulator.
6.  Portfolio concentration analysis.
7.  Benchmark comparisons.
8.  Goal tracking.
9.  Tax reports.
10. Statement import automation.

**Deliverable:** Expanded investment intelligence platform.

------------------------------------------------------------------------

## 15. Acceptance tests

Before declaring version 1 complete, verify:

  -----------------------------------------------------------------------
  Test                                Expected outcome
  ----------------------------------- -----------------------------------
  Add a stock                         Instrument registered

  Add existing stock again            Existing history reused

  Add mutual fund                     Correct scheme/plan identified

  Fetch same historical range twice   No duplicate records or redundant
                                      fetch

  Provider unavailable                Cached data served with freshness
                                      warning

  Provider returns invalid data       Invalid data rejected/quarantined

  Record SIP instalment               Correct units calculated

  Record partial sale                 Remaining position and cost basis
                                      correct

  Calculate XIRR                      Matches reference result

  Trigger alert                       One event generated

  Re-evaluate same active condition   Duplicate suppressed

  Telegram delivery fails             Delivery retried safely

  Market holiday                      No normal trading-day assumption

  Restart backend                     Database and jobs recover

  Generate chart                      Image appears in Telegram

  Generate report                     CSV/PDF arrives in Telegram

  Restore backup                      Financial records remain consistent
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 16. First milestone: exact build target

Do not build the entire application at once.

The first milestone should be **Foundation + Data Infrastructure**.

It must deliver:

1.  MongoDB Atlas connection.
2.  Stock and mutual fund instrument registration.
3.  FYERS historical stock data integration.
4.  MFapi historical NAV integration.
5.  Historical data storage.
6.  Missing-date detection.
7.  Incremental synchronization.
8.  Duplicate prevention.
9.  Provider sync status and error logs.
10. FastAPI endpoints to query stored records.
11. Basic tests proving repeated historical requests use MongoDB rather
    than external APIs.

After this milestone, build the investment ledger and SIP calculations.
Then add the Telegram interface, charts, reports and alerts.

------------------------------------------------------------------------

## 17. Final architectural decisions

These are the decisions to preserve throughout development:

1.  **Telegram-first:** Normal Telegram messages, inline keyboards,
    charts and documents are the main interface. No separate dashboard
    is required for v1.
2.  **MongoDB-first:** Historical data is persisted and reused. External
    APIs are not called on every screen request.
3.  **Free-data-first:** Start with FYERS and MFapi/AMFI, subject to
    current quotas and terms.
4.  **Math-first:** All financial calculations are deterministic,
    documented and tested.
5.  **Ledger-first:** Transactions are the source of truth for holdings
    and returns.
6.  **Separate data types:** Stock prices and mutual fund NAVs have
    different update and analysis rules.
7.  **Incremental processing:** Update only changed data and affected
    calculations.
8.  **Auditable alerts:** Every alert records the rule, input value,
    timestamp and delivery state.
9.  **No automatic trading:** The system monitors and informs; the user
    makes investment decisions.
10. **Minimal infrastructure:** FastAPI, MongoDB Atlas, APScheduler and
    Docker are enough initially.
11. **No mandatory AI:** The platform must remain fully functional
    without an LLM.
12. **Data licensing:** Verify storage and usage rights for every
    external provider.

------------------------------------------------------------------------

## 18. Recommended build order

**The practical order is:**

`MongoDB → Data Providers → Historical Cache → Transactions → SIPs → Financial Calculations → Telegram Menus → Telegram Charts → Alerts → Reports → Deployment`

The most important first success criterion is simple:

> Add an Indian stock and a mutual fund, download their available
> historical data once, persist it in MongoDB Atlas, and prove that
> subsequent requests use the stored data rather than repeatedly calling
> external APIs.

Once that works, the rest of the system can be developed on a reliable
foundation.
