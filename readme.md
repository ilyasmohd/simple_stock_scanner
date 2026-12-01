# Zerodha portfolio reader

## Setup

1. In the Kite developer console, set the app's redirect URL to this exact URL:

`http://127.0.0.1:8765/kite/callback`

Do not omit `:8765`. A URL without the port uses port 80, but this FastAPI app
listens on port 8765, so Kite would not reach the callback handler.

2. Keep the API credentials in `zerodha_secrets.json` beside `zerodha_portfolio.py`.
3. Install the dependencies if needed:

```powershell
.\venv-yfinz\Scripts\python.exe -m pip install fastapi uvicorn kiteconnect
```

CSV uploads from the portfolio page also require `python-multipart`:

```powershell
.\venv-yfinz\Scripts\python.exe -m pip install python-multipart
```

The portfolio indicator page also uses Yahoo Finance through `yfinance`:

```powershell
.\venv-yfinz\Scripts\python.exe -m pip install yfinance pandas numpy
```

4. Start the FastAPI app:

```powershell
.\venv-yfinz\Scripts\python.exe .\zerodha_portfolio.py
```

The app opens `http://127.0.0.1:8765` in the default browser. Select **Login
with Kite**, complete the Kite login, and Kite will redirect to the app's
callback. The app exchanges the short-lived request token automatically and
renders the holdings page. Each holding includes RSI (14), EMA 10/20/50/200,
and MACD, signal, and histogram values from [stock_indicators.py](stock_indicators.py).
API credentials and access tokens remain server-side.

The reusable Kite access token is stored in
`db_operations/stocks_data.db`, table `login_token`, with its insertion time
in `created_at`. When the stored token was created today, the app uses it
directly. When it is missing, from an earlier date, or rejected by Kite, the
app asks for a new Kite login and replaces the stored token and timestamp.

## Sector status dashboard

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
