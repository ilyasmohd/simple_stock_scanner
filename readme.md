# Sector dashboard and Zerodha portfolio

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
company name, sector, industry, profit/loss, and invested amount. Zerodha's
holdings response does not provide the original buy date, so it is marked as
unavailable rather than showing the authorised/sellable date. The page does
not run or display EMA, RSI, or other scanner calculations.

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
symbol, company name, industry, market-cap, and stock-note columns. Company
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
stores invested symbols in an `Invested Stocks` worksheet and moves them to the
top of each weekly stock grid; ignored symbols appear at the bottom. Notes do
not change the row ordering.
Symbol codes use larger, readable text, with horizontal table scrolling on
narrow screens.
The dashboard's **Invested Stocks** page lists every active investment with its
latest classified sector and market cap from the scan CSV. Notes can be edited
there, and unchecking **Invested** removes the stock from the list and the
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
risk/reward, planned investment amount, buy date, and a TradingView screenshot.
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
