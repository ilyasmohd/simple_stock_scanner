#!/usr/bin/env python3
"""
screener_4hr.py

Suggest stocks that currently have a "BUY" or "STRONG_BUY" status according to the
Relative Strength indicator computed by long_indicator.py.

Usage:
    python screener_4hr.py NSE:RELIANCE TATAMOTORS
    python screener_4hr.py               # uses invested symbols from masterdata_excels/ticker-master-data.xlsx -> 'Invested Stocks'
    python screener_4hr.py --timeframe 1d
    python screener_4hr.py --csv results.csv

The script:
  - Imports ``run_for_symbol`` from ``long_indicator.py``.
  - Loads the master-data workbook ``masterdata_excels/ticker-master-data.xlsx``
    (relative to this script) and extracts the symbols listed as "Invested" in the
    worksheet named "Invested Stocks".
  - For every requested symbol (or the invested ones when none given),
    runs ``long_indicator.run_for_symbol`` on the given ``--timeframe`` and returns
    the most recent ``stock_status`` value.
  - Prints the symbols whose latest status is ``BUY`` or ``STRONG_BUY``.
  - Writes the matching pairs to a CSV file. For 4h, only a completed
    same-day NSE candle is used.
"""

import argparse
import csv
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

# Try to import the long_indicator module. It must expose run_for_symbol and RSSettings.
try:
    from long_indicator import normalize_timeframe, run_for_symbol
except ImportError as exc:
    print(f"ERROR: Could not import long_indicator: {exc}", file=sys.stderr)
    sys.exit(1)

# Path to the master data Excel file referenced by sector_status.py
MASTERDATA_PATH = (
    Path(__file__).resolve().parent
    / "masterdata_excels"
    / "ticker-master-data.xlsx"
)

INVESTED_SHEET_NAME = "Invested Stocks"
STATUS_BUY = "BUY"
STATUS_STRONG_BUY = "STRONG_BUY"


def load_invested_from_xlsx() -> set[str]:
    """Return the set of symbols marked as 'Invested' in the 'Invested Stocks' sheet of the master data workbook."""
    candidates = [
        Path(__file__).resolve().parent / "masterdata_excels" / "ticker-master-data.xlsx",
        Path.cwd() / "masterdata_excels" / "ticker-master-data.xlsx",
        Path(__file__).resolve().parent.parent / "masterdata_excels" / "ticker-master-data.xlsx",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return _read_invested_symbols(candidate)
    raise FileNotFoundError("Master-data workbook not found in the expected locations")


def _read_invested_symbols(path: Path) -> set[str]:
    try:
        df = pd.read_excel(path, sheet_name=INVESTED_SHEET_NAME)
    except Exception as exc:
        raise ValueError(f"Error reading Excel file {path}: {exc}") from exc

    # Locate the columns by header name (case-insensitive), like sector_status.py does.
    headers = {str(col).strip().casefold(): col for col in df.columns}
    if "symbol" not in headers:
        raise ValueError(f"Column 'Symbol' not found in sheet '{INVESTED_SHEET_NAME}' of {path}")
    if "invested" not in headers:
        raise ValueError(f"Column 'Invested' not found in sheet '{INVESTED_SHEET_NAME}' of {path}")

    symbol_col = headers["symbol"]
    invested_col = headers["invested"]

    invested_symbols = set()
    for _, row in df.iterrows():
        raw_symbol = row.get(symbol_col)
        value = row.get(invested_col)
        if str(value).strip().casefold() in {"true", "1", "1.0", "yes"}:
            if pd.isna(raw_symbol) or not str(raw_symbol).strip():
                raise ValueError(f"Invested row in {path} has no symbol")
            symbol = str(raw_symbol).strip().upper()
            invested_symbols.add(symbol)
    return invested_symbols


def completed_4h_candle(now: datetime) -> tuple[pd.Timestamp, str]:
    """Return the start and close-time label of today's latest completed NSE candle."""
    now = now.astimezone(ZoneInfo("Asia/Kolkata"))
    if now.time() >= time(15, 30):
        return pd.Timestamp(now.replace(hour=13, minute=15, second=0, microsecond=0)), "1530"
    if now.time() >= time(13, 15):
        return pd.Timestamp(now.replace(hour=9, minute=15, second=0, microsecond=0)), "1315"
    raise ValueError("No 4h NSE candle has completed today; run after 13:15 IST")


def latest_status(
    symbol: str, timeframe: str = "4h", candle_start: pd.Timestamp | None = None
) -> str:
    """
    Run long_indicator.run_for_symbol for `symbol` on the given `timeframe`
    and return the most recent (last row) value of the `stock_status` column.
    """
    if candle_start is None:
        result = run_for_symbol(symbol, timeframe=timeframe)
        status = result.iloc[-1]["stock_status"]
    else:
        result = run_for_symbol(symbol, timeframe=timeframe, completed_4h_start=candle_start)
        if candle_start not in result.index:
            raise ValueError(f"Missing completed candle for {symbol}: {candle_start}")
        status = result.loc[candle_start, "stock_status"]
    if pd.isna(status):
        raise ValueError(f"Insufficient data to determine stock status for {symbol}")
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Find stocks with BUY or STRONG_BUY status using long_indicator.py"
    )
    parser.add_argument(
        "symbols", nargs="*", help="Stock symbols to evaluate (e.g., NSE:RELIANCE)"
    )
    parser.add_argument(
        "--timeframe", default="4h", help="Timeframe for analysis (default: 4h)"
    )
    parser.add_argument(
        "--csv", metavar="FILE", help="Write results to a CSV file (symbol,status)"
    )
    args = parser.parse_args(argv)

    try:
        timeframe = normalize_timeframe(args.timeframe)
        candle_start, close_label = (
            completed_4h_candle(datetime.now(ZoneInfo("Asia/Kolkata")))
            if timeframe == "4h" else (None, None)
        )
        symbols_to_check = args.symbols if args.symbols else sorted(load_invested_from_xlsx())
        if not symbols_to_check:
            raise ValueError("No symbols to analyze")
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    auto_invest_dir = Path(__file__).resolve().parent / "auto_invest"
    if candle_start is not None:
        default_out = auto_invest_dir / f"screener_4hr_{candle_start:%Y-%m-%d}_{close_label}.csv"
        print(f"Using completed NSE candle starting {candle_start:%Y-%m-%d %H:%M} IST")
    else:
        today = datetime.now().strftime("%Y-%m-%d")
        default_out = auto_invest_dir / f"screener_4hr_{today}.csv"
    out_path = Path(args.csv) if args.csv else default_out

    buy_or_strong = []
    errors = []
    for sym in symbols_to_check:
        print(f"Analyzing {sym}...", end="\n", flush=True)
        try:
            status = latest_status(sym, args.timeframe, candle_start)
        except Exception as exc:
            errors.append((sym, str(exc)))
            continue
        if status in (STATUS_BUY, STATUS_STRONG_BUY):
            buy_or_strong.append((sym, status))
    if errors:
        print("Errors while analyzing some symbols:", file=sys.stderr)
        for sym, err in errors:
            print(f"  {sym}: {err}", file=sys.stderr)
        print("No results were written.", file=sys.stderr)
        if out_path.exists():
            print(f"Warning: an older file still exists at {out_path}; do not use it as this run's result.", file=sys.stderr)
        return 1

    if buy_or_strong:
        print(f"Stocks with BUY or STRONG_BUY status ({args.timeframe} timeframe):\n")
        for sym, st in buy_or_strong:
            print(f"  {sym}: {st}")
    else:
        print("No stocks found with BUY or STRONG_BUY status.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["symbol", "status"])
        for sym, st in buy_or_strong:
            writer.writerow([sym, st])
    print(f"\nResults written to {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
