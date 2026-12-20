# Sector dashboard and Zerodha portfolio

## 4-hour stock screener

Run `python .\screener_4hr.py` when needed; it does not schedule itself. On a
normal NSE trading day the scan prefers the current forming 4-hour candle,
including at 10:00, 12:30 and 13:00 IST. It requires the hourly data so far for
both the stock and NIFTY. If unavailable, it uses their latest matching completed
candle, no more than three IST calendar dates before the scan date. For example,
Monday may use Friday; Tuesday cannot. Different stocks can use different
candles. A stock without a suitable candle or status is excluded, and its error
is reported while the remaining stocks are processed. If every stock fails,
the scan fails and does not write results.

A forming candle and its signal can change before it closes. Yahoo data may be
delayed, and timestamps alone cannot guarantee freshness. The scan assumes
normal sessions (09:15-13:15 and 13:15-15:30 IST); shortened and special NSE
sessions are not supported. An older output file is not deleted on failure;
check the exit code and warnings before using it. By default, hourly prices are
requested for 720 days, within Yahoo's 730-day hourly-history limit.

Successful scans write BUY and STRONG_BUY rows to
`auto_invest\screener_4hr_YYYY-MM-DD_1315.csv` or
`auto_invest\screener_4hr_YYYY-MM-DD_1530.csv`. Before 13:15 IST the scan uses
the `1315` filename; from 13:15 onward it uses `1530`. These are scan-window
labels, not necessarily the actual signal candle. Re-running the same window
overwrites its file. `--csv FILE` overrides the output path. The existing
`--timeframe` option supports other intervals; this candle selection and these
filenames apply only to 4h.

The `Invested Stocks` sheet is the candidate list: the screener reads rows
whose Invested flag is true, not live portfolio holdings. Each 4h run records
every analyzed symbol, its signal or error, actual candle start and
forming/completed state, and run time in
`db_operations/stocks_data.db`, even when analysis fails. A history write
failure prevents a new output file. The CSV remains a BUY-only list, not an
exit-order list, and the screener does not place orders. History starts when
this feature is used; old scans cannot be reconstructed automatically.

## Investing from the 4-hour screener

### Review and confirm in the portfolio dashboard

Start the dashboard, open **Zerodha portfolio**, and select **Run 4-hour
screener and review investments**. The scan runs immediately and shows BUY and
STRONG BUY signals, candle details and any per-stock errors. It does not need
a broker quote or place orders. The page also displays the last successful scan
after a refresh, with its scan time; a new failed scan does not make old
signals current.

To invest, select **Prepare buy review**. This separately requires a Zerodha
login, available balance and portfolio data. Selecting Zerodha as the price
source also requires Kite quote permission. A broker error is shown without
hiding the scan results; it does not place orders or
enable approval. Each review uses the displayed scan's unique output file,
checked against its recorded results. The scan must be less than one hour old,
from the current IST date and scan window. A failed scan cannot silently reuse
an older CSV. An empty candidate list does not mean stocks omitted due to errors
were checked. The normal-session and market-data limitations above still apply.

Set `investment_price_source` in `application_settings.json` (or Application
Settings) to `zerodha` or `yfinance`. The selected source is fixed
for each review, including approval, buy checks and GTT setup. Yahoo requires
permission for automated data collection and says its data is not intended
for trading or investing. Yahoo data may be delayed or inaccurate. The app
does not check Yahoo quote timestamps or reject quotes based on their age;
check the price in Kite before confirming an order.

The review snapshots Kite's available equity cash once. For every candidate it
uses the selected quote, the setup planner's configured daily ATR period and
multiplier, and a tick-rounded stop to calculate
`floor((starting cash * 1%) / (quote - stop))`. The same starting cash is
used for every candidate. A 2:1 target is shown; the tradebook recalculates
that target using the actual average fill price. Sector and industry are taken
from local data when available, otherwise shown as Unknown. The tradebook notes
include the scan signal, review quote, daily ATR, EMA10, EMA20, daily RSI14
when available, starting cash, and broker order ID.

Select the stocks you want, review their estimated costs and the stop trigger
and GTT sell limit, then confirm. The default sell limit is 2% below the stop,
rounded down to the instrument tick; you can change the discount before
confirmation. The system blocks confirmation if the estimated selected cost
exceeds starting or current available cash, or if a current quote exceeds the
per-stock risk budget. It rechecks cash, current price, NSE holdings, positions,
orders and local history before each buy. **BSE holdings, positions and orders
are not checked for duplicates. Check them in Kite before approving any buy.**
A review expires when its scan or review is over one hour old, at
the next IST date, or when the 13:15 scan window begins. Missing or stale
candle metadata also blocks approval and new queued buys, so reviews created
before candle metadata was introduced must be scanned again. Past exposure and unresolved attempts
remain blocked; use the manual re-entry procedure below when appropriate.

**Confirmation places real market orders.** Cash and risk are estimates, not
hard spending or loss limits: market prices, gaps, automatic market protection,
fees and other activity can change execution. Ten positions at 1% risk each
can have approximately 10% combined planned risk, and losses can be greater.
The monitor sends one buy at a time. After a confirmed full fill it records
the actual quantity and average price in the tradebook and requests a
single-trigger CNC sell GTT. It verifies the returned GTT is active before
proceeding to the next buy. Remaining unsubmitted buys are halted if the scan
is over 24 hours old, including after a weekend, or a signal candle is more
than three calendar dates old; already submitted orders still need monitoring.
No target sell order is placed.

A GTT submits a **limit order** when triggered; it may not execute, and a
triggered unfilled GTT must be handled in Kite. Equity GTT sells may need CDSL
authorization unless a relevant DDPI/POA is in place. A partial fill, rejected
order, uncertain submission, unconfirmed GTT, or invalid stop stops further
buys and requires attention in Kite. Partial fills are not automatically
protected or journaled; reconcile and protect them manually. An accepted buy
is not treated as a fill. The status page shows the last observed status, not
a guarantee that an active GTT remains active.

Keep the dashboard process and computer running, awake, connected, and logged
in. AMOs can fill the next trading day, so monitor them and renew the Zerodha
login as needed; the application cannot protect a fill while it is stopped,
offline or unauthenticated. Restarting resumes read-only monitoring of known
order/GTT IDs; an interrupted submission is never retried automatically.
If you stop monitoring from the status page, first check every order, fill and
GTT in Kite and take responsibility for pending or unprotected shares. Stopping
monitoring does **not** cancel broker orders. Keep the local database and
workbook backed up; do not run multiple copies on separate machines against the
same account. Run only one dashboard process when updating the workbook.
No live broker order or GTT is exercised by the automated tests.

### Command-line investing

`auto_invest_4hr.py` reads today's IST scan-window file: `1315` before 13:15
and `1530` from 13:15 onward.
It fails if that file is missing rather than falling back to an older scan.
Run it only after the screener succeeds; a failed scan can leave an older
file with the same name. Preview the intended orders first:

```powershell
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --dry-run
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --qty 1
```

The second command submits real orders, one share per symbol by default.
For an explicitly selected scan, use `--session 1315` or `--session 1530`;
for a previous date, specify both `--date YYYY-MM-DD` and `--session`.
Alternatively, `--csv FILE` selects a particular file. Previous scans can
contain stale signals. A dry run validates and displays the input without
connecting to Kite or checking prior order attempts.

The whole CSV must have `symbol,status` headers and only BUY or STRONG_BUY
rows. Blank, duplicate, malformed, or non-NSE symbols and invalid statuses
abort the run before orders are submitted. `NSE:ABC` and `ABC.NS` are
converted to Kite's `ABC` format. A valid header-only file places no orders.
The screener normally analyzes stocks marked invested in the workbook, not
the current Zerodha portfolio.

Before each order, the script fetches Kite holdings, net positions, and the
current order book. It skips candidates already held (including T+1 and MTF
holdings or positive CNC/MTF positions), filled in today's order book, or
having a pending NSE buy order. Broker errors or malformed NSE responses stop
further orders. **BSE holdings, positions and orders are ignored for duplicate
checks**, so manually check Kite for the same company before investing.
Intraday MIS positions alone are not treated as delivery holdings.

Each order is an NSE CNC delivery BUY with a DAY validity and Zerodha's
automatic market protection (`-1`). Market protection can convert the order
to a limit order, so an order is not guaranteed to execute. The script does
not check available funds or enforce a maximum budget.
Kite's returned order ID only confirms submission; check its order book for
rejections, pending orders, partial fills, and completed trades. Prices can
change and AMOs use the next trading session's prices.

Normal weekday regular orders are sent from 09:15 until 15:30 IST. NSE equity
AMOs are accepted from 16:00 until 08:58 IST, except Zerodha's 01:00-05:30
maintenance window. The script refuses orders outside these windows. In
particular, run the 15:35 scan first but wait until 16:00 to submit its AMOs.
Holidays and special sessions are not detected; broker rules and acceptance
windows may change. API orders also require a registered static IP; configure
the proxy below or use an appropriately registered direct connection.

Before submitting, the script records an attempt per scan and symbol in the
`auto_invest_orders` table in `db_operations/stocks_data.db`. A later run
skips already attempted symbols, including failed, interrupted, or uncertain
attempts, even if the quantity changes. New symbols in the same scan may still
be submitted. Previously observed holdings and earlier attempts also block
automatic re-entry across scans. This history only covers what the system has
observed since installation; it cannot detect stocks sold before then.

After personally confirming that a stock has been completely sold and no buy
is pending, approve re-entry explicitly for that run:

```powershell
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --allow-reentry RELIANCE
```

Use the option once per approved symbol; it does not override live
holdings/pending-order checks, an existing attempt for the same scan, or
unresolved attempts. A filled order still shown in today's order book is
conservatively treated as exposure, even if you have since sold it.

If a request fails or the program stops, its outcome may be unknown: reconcile
the order and fills in Kite before taking further action. The script does not
automatically retry attempted symbols. An accepted order whose final state
cannot be confirmed is also considered unresolved across scans, even with
`--allow-reentry`. After manually checking Kite's orders and trades, and only
when the symbol is neither held nor pending, you can acknowledge unresolved
attempts with:

```powershell
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --resolve-uncertain RELIANCE
```

This is your confirmation, not automatic broker reconciliation. It never
reopens the original scan; a later scan still needs `--allow-reentry`.
An accepted, cancelled, or rejected order remains blocked for its original
scan. The guard uses this local database: deleting/restoring it, running on
another machine, using a differently named custom CSV, or submitting direct
orders can bypass local tracking. Live broker checks reduce but cannot eliminate
races with other trading systems. Standard screener filenames identify the
same scan even when copied. Back up the database and reconcile before changing
records. A blocked historical attempt or unknown outcome returns a nonzero
exit code; normal held/pending skips do not.

### Viewing scan and investment history

Export the database history to a **new** Excel file; the script never
overwrites an existing report or the master workbook:

```powershell
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --report .\investment-history.xlsx
```

The report contains separate Scans, Decisions, Exposure, and Orders sheets;
dashboard batch and GTT details are shown on the investment status page.
Exposure lists holdings or fills previously observed by the program; it is
history, not a current portfolio. To refresh tracked order statuses from Kite
before exporting, use:

```powershell
.\.venv\Scripts\python.exe .\auto_invest_4hr.py --refresh-status --report .\investment-history-new.xlsx
```

Kite's order book is transient and this only updates orders it currently
returns. The report's status is the last observed status, not a live feed;
blank or old statuses require checking Kite manually. Excel is only an export:
editing it does not update the database or authorize an order.

`zerodha_buy.py` can also submit a single real order directly, for example
`python .\zerodha_buy.py RELIANCE 1` or
`python .\zerodha_buy.py RELIANCE 1 --limit 1200`. Direct orders do not use
the portfolio or scan duplicate guards. It uses the same stored daily Kite access token and
proxy configuration as `zerodha_sell.py`; log in through the sector dashboard
first. Both programs select the token using the computer's local date.

## Zerodha portfolio

The Zerodha holdings page is served by the sector dashboard at
`http://127.0.0.1:8001/zerodha-portfolio`; no second portfolio server is needed.
In the Kite developer console, set the redirect URL to
`http://127.0.0.1:8001/callback`. Keep the API credentials in
`zerodha_secrets.json` beside the application.
The `api_key` in this file must be the API key for that same Kite app; the
`secret_key` is used later, after Kite redirects back to `/callback`. If Kite
returns `Invalid api_key` on its login page, update `api_key` from the
developer console—the secret cannot correct an invalid API key. When rotating
the app secret, also replace `secret_key` in this local file.
The `status` column for the Zerodha row in `static_ip/my_ips.csv` controls API
connections: `active` uses that row's proxy settings, while `inactive` sends
requests directly from the machine running the dashboard.

Start the sector dashboard with `sector_status.py` as described below. The
**Zerodha Portfolio** link uses the existing Kite access token stored in
`db_operations/stocks_data.db`. If today's token is missing or rejected, the
dashboard sends you through Kite login; after login returns to the dashboard,
click **Zerodha Portfolio** again.

The page reads active holdings directly from Kite and displays the symbol,
company name, sector, industry, profit/loss, and invested amount. It loads the
daily `long_indicator` status separately for each supported NSE or BSE holding,
with the date of the latest available Yahoo Finance bar. The current day's bar
can change during market hours and the data can be delayed; an unavailable
indicator is shown explicitly. Rows are colored by daily indicator: red for
downtrend, yellow for mixed or waiting signals, green for buy, and a stronger
green for strong buy. Loading, unavailable, and other signals stay neutral;
colors do not represent profit or loss. Holdings sort downtrends first, then
mixed/waiting, buy, strong buy, and neutral or unavailable results. Sorting
updates as indicators load and pauses while a table row has focus. For NSE
holdings ending in `-BE`, the indicator
looks up the base symbol without that suffix and labels the lookup used; the
holding and order symbols are not changed. The base-symbol indicator may not
reflect the exact traded series. These statuses are not sell recommendations.
Zerodha's
holdings response does not provide the original buy date, so it is marked as
unavailable rather than showing the authorised/sellable date. The top summary
also shows Kite's equity `available.live_balance`, which is not necessarily
withdrawable cash. If the balance request fails, holdings remain visible and
the balance box displays the error instead of a zero balance.

## Sector status dashboard

The sticky top navigation provides links to the Dashboard, Portfolio, Shortlist,
Weekly Rankings, and Tradebook from every dashboard page; the current section is
highlighted.

The sector dashboard reads
`chartink_csv/Backtest Final-Stock-Selection-Screen.csv` and ranks sectors by
distinct symbols in each of the latest three calendar months available in that
file. Repeated scan rows for the same symbol and sector count only once.
Sector stock lists are grouped into Monday-to-Sunday calendar weeks clipped to
the month boundaries; each week includes only symbols scanned during that week.
Rows classified under the `Indices` sector are excluded from rankings, stock
lists, and monthly stock totals.
Sector detail pages show populated weeks newest-first in full-width tables with
symbol, company name, industry, market-cap, daily indicator, and stock-note columns.
Each week sorts by the current daily indicator: strong buy, buy, mixed/waiting
(including up-or-sideways), unavailable, then downtrend. Symbols with the same
priority remain alphabetical. Statuses load asynchronously, with one request
per distinct symbol per page; sorting pauses while a row has focus. Indicators
for older weeks still show the latest available daily data, not historical
signals from that week. The Copy symbols button copies each distinct stock with
a loaded BUY or STRONG BUY signal; wait for indicators to load for a complete
list. Data can be delayed, can change during market hours,
and is not a buy or sell recommendation. Sector symbols are looked up on NSE
without requiring a Zerodha login; a terminal `-BE` is removed for the lookup,
and the lookup symbol is displayed. Company
names and industry values are read from
`masterdata_excels/ticker-master-data.xlsx`; unmatched symbols have blank cells.
Industry names use title case. Market-cap labels come from the CSV's
`Marketcapname` column.

Stock notes are stored in a dedicated `Stock Notes` worksheet in
`masterdata_excels/ticker-master-data.xlsx`, so notes also work for symbols not
listed in its sector worksheets. Click **Save** for a note; saving an empty
note removes that symbol's note entry. Rows with notes are highlighted in a
soft amber color, except invested rows (which stay green) and ignored rows
(which keep their gray styling). The **Ignore** checkbox immediately grays out
the row and stores that symbol in a separate `Ignored Stocks` worksheet;
unchecking it removes the entry. The mutually exclusive **Invest** checkbox
stores invested symbols in an `Invested Stocks` worksheet. Invest, Ignore, and
notes no longer change the daily-indicator ordering within a weekly stock grid.
Symbol codes use larger, readable text, with horizontal table scrolling on
narrow screens.
The dashboard's **Invested Stocks** page lists every active investment with its
latest classified sector and market cap from the scan CSV. Its daily indicator
loads asynchronously using the same NSE lookup as sector pages; an unavailable
indicator is shown explicitly and does not change the existing stock order.
Notes can be edited there, and unchecking **Invested** removes the stock from the list and the
`Invested Stocks` worksheet.

## Stock setup planner

Open **Setup Planner** from the top navigation or at
`http://127.0.0.1:8001/stock-setups` to record an entry price, ATR, and stop
loss for a shortlisted stock. Existing Shortlist symbols are offered as
suggestions, and any symbol can be entered manually. Setups are saved in the
`Stock Setups` worksheet of `masterdata_excels/ticker-master-data.xlsx`, one
row per symbol; saving an existing symbol updates its values and timestamp.
When a symbol is entered or selected, the page fetches its latest available
price, configurable Wilder ATR, and 10- and 20-day EMAs using daily Yahoo
Finance data. Select the 10EMA, 20EMA, 2×ATR, or 3×ATR
level as the stop, or enter a custom stop price. The percentage risk from entry,
target, and position sizing recalculate as the entry, stop, or account capital
changes. The planner shows the maximum account-risk and expected-profit
percentages beside their amounts, the target's percentage above or below LTP,
and deployed capital as a percentage of account capital. Its compact layout
adapts to short screens. ATR
period, default ATR multiple, and risk/reward ratio are managed
from the **Settings** page and stored in `application_settings.json`. Yahoo
Finance prices may be delayed, and these values are planning aids, not
universal trading rules. Previously saved setup rows retain their saved values.

## Tradebook

Open **Tradebook** from the sector dashboard to record a planned or completed
trade. Each entry stores the symbol, buy price, sector, industry, stop loss,
risk/reward, planned investment amount, buy date, and an optional TradingView
screenshot. A screenshot can also be added later on a trade without one.
For such entries, open the NSE TradingView chart, set it up as desired, return
to the tradebook, and choose **Capture chart**. Your browser asks you to select
the chart tab or window; verify the selected source before sharing. Only a
single frame is saved locally, and sharing stops immediately afterward. Tab
capture requires browser support and permission; manual screenshot upload
remains available as an alternative.
For long trades, enter a target price and the page calculates R:R as
`(target - buy price) / (buy price - stop loss)`; the stop must be below the
buy price and the target above it. Entries are saved newest-first in the
`Tradebook` worksheet of
`masterdata_excels/ticker-master-data.xlsx`; PNG, JPEG, and WebP screenshots
(up to 8 MB each) are stored in the `tradebook_images` folder beside the
application. For the first exit, record the actual average buy price, total
shares bought, and the shares sold in that fill. Use **Add another exit** for
each later partial sale; the journal tracks shares remaining and cumulative
realized P&amp;L, and marks the position closed when all shares are sold. Each
fill, its plan comparison, and its optional note are stored in the
`Tradebook Exits` worksheet. Existing single-exit records are migrated to that
ledger. P&amp;L excludes brokerage, taxes, and other fees. Entry notes and the
notes for each exit appear side by side. Back up the workbook and image folder
together. The page records trades but does not place orders.

Keep the existing sector-specific stock worksheets as they are. The dashboard
uses them as its stock and industry reference, while notes, ignored symbols,
investments, and trade history each have their own worksheet. Combining the
sector worksheets is unnecessary for the tradebook and would require changing
those existing lookups.

The main dashboard links to **Weekly Sector Rankings**, which ranks every
classified sector by distinct stocks for each populated week in those same
months. The page shows top-five bar charts for all three months first, with
weeks in calendar order and rank movement for sectors that remain in the top
five. Months are shown newest-first. Complete all-sector weekly rankings follow
the charts, grouped by month and newest-week-first. Stocks are counted only in
the week they were scanned and are not carried forward.
Each sector row also shows the weekly large-, mid-, and small-cap counts. The
sector names link to their month-specific stock lists. Every displayed stock
symbol links to its NSE chart on TradingView and opens in a new browser tab.

Start it from the repository root:

```powershell
.\.venv\Scripts\python.exe .\sector_status.py
```

The dashboard opens at `http://127.0.0.1:8001`. The monthly rankings are also
available as JSON at `http://127.0.0.1:8001/api/sector-summary`.
