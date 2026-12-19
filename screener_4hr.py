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
  - Writes the matching pairs to a CSV file. For 4h, prefers the forming
    candle and otherwise uses a recent completed candle.
"""

import argparse
import csv
import sqlite3
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import investment_history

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


def scan_4h_window(now: datetime) -> tuple[pd.Timestamp, str]:
    """Identify today's scan window independently of the selected data candle."""
    now = now.astimezone(ZoneInfo("Asia/Kolkata"))
    if now.time() >= time(13, 15):
        return pd.Timestamp(now.replace(hour=13, minute=15, second=0, microsecond=0)), "1530"
    return pd.Timestamp(now.replace(hour=9, minute=15, second=0, microsecond=0)), "1315"


def latest_4h_status(symbol: str, as_of: datetime) -> tuple[str, pd.Timestamp, str]:
    result = run_for_symbol(symbol, timeframe="4h", as_of_4h=pd.Timestamp(as_of))
    candle = result.attrs.get("signal_candle_start")
    state = result.attrs.get("signal_candle_state")
    if result.empty or not isinstance(candle, pd.Timestamp) or state not in {"forming", "completed"}:
        raise ValueError(f"No valid 4-hour candle metadata for {symbol}")
    if result.index[-1] != candle:
        raise ValueError(f"Indicator candle does not match the selected candle for {symbol}")
    status = result.iloc[-1]["stock_status"]
    if not isinstance(status, str) or not status.strip():
        raise ValueError(f"Insufficient data to determine stock status for {symbol}")
    return status, candle, state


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
        scan_time = datetime.now(ZoneInfo("Asia/Kolkata"))
        window_start, close_label = (
            scan_4h_window(scan_time)
            if timeframe == "4h" else (None, None)
        )
        symbols_to_check = args.symbols if args.symbols else sorted(load_invested_from_xlsx())
        if not symbols_to_check:
            raise ValueError("No symbols to analyze")
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    auto_invest_dir = Path(__file__).resolve().parent / "auto_invest"
    if window_start is not None:
        default_out = auto_invest_dir / f"screener_4hr_{scan_time:%Y-%m-%d}_{close_label}.csv"
        print("Using a forming 4-hour candle when available; otherwise a recent completed candle.")
    else:
        today = datetime.now().strftime("%Y-%m-%d")
        default_out = auto_invest_dir / f"screener_4hr_{today}.csv"
    out_path = Path(args.csv) if args.csv else default_out

    buy_or_strong = []
    errors = []
    scan_results = []
    candle_details = {}
    for sym in symbols_to_check:
        print(f"Analyzing {sym}...", end="\n", flush=True)
        try:
            if window_start is not None:
                status, candle, state = latest_4h_status(sym, scan_time)
                candle_details[sym] = (candle.isoformat(), state)
                print(f"  {sym}: {status}; candle {candle:%Y-%m-%d %H:%M} IST ({state})")
            else:
                status = latest_status(sym, timeframe)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            errors.append((sym, error))
            scan_results.append((sym, None, error))
            continue
        scan_results.append((sym, str(status), None))
        if status in (STATUS_BUY, STATUS_STRONG_BUY):
            buy_or_strong.append((sym, status))
    if window_start is not None:
        try:
            investment_history.record_scan(window_start.isoformat(), out_path, scan_results, candle_details)
        except (OSError, sqlite3.Error) as exc:
            print(f"Could not record scan history: {exc}. No results were written.", file=sys.stderr)
            return 1
    if errors:
        print("Errors while analyzing some symbols:", file=sys.stderr)
        for sym, err in errors:
            print(f"  {sym}: {err}", file=sys.stderr)
        if window_start is None or len(errors) == len(symbols_to_check):
            print("No results were written.", file=sys.stderr)
            if out_path.exists():
                print(f"Warning: an older file still exists at {out_path}; do not use it as this run's result.", file=sys.stderr)
            return 1
        print("Partial scan: failed symbols are excluded from the results.", file=sys.stderr)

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
