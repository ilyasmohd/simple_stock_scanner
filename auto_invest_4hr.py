#!/usr/bin/env python3
"""
auto_invest_4hr.py

Suggest stocks that currently have a "BUY" or "STRONG_BUY" status according to the
Relative Strength indicator computed by long_indicator.py.

Usage:
    python auto_invest_4hr.py NSE:RELIANCE TATAMOTORS
    python auto_invest_4hr.py               # uses invested symbols from masterdata_excels/ticker-master-data.xlsx -> 'Invested Stocks'
    python auto_invest_4hr.py --timeframe 1d
    python auto_invest_4hr.py --csv results.csv

The script:
  - Imports ``run_for_symbol`` from ``long_indicator.py``.
  - Loads the master-data workbook ``masterdata_excels/ticker-master-data.xlsx``
    (relative to this script) and extracts the symbols listed as "Invested" in the
    worksheet named "Invested Stocks".
  - For every requested symbol (or the invested ones when none given),
    runs ``long_indicator.run_for_symbol`` on the given ``--timeframe`` and returns
    the most recent ``stock_status`` value.
  - Prints the symbols whose latest status is ``BUY`` or ``STRONG_BUY``.
  - Optionally writes the matching pairs to a CSV file.
"""

import argparse
import sys
from pathlib import Path

# Try to import the long_indicator module. It must expose run_for_symbol and RSSettings.
try:
    from long_indicator import run_for_symbol, RSSettings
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
    return set()


def _read_invested_symbols(path: Path) -> set[str]:
    import pandas as pd

    try:
        df = pd.read_excel(path, sheet_name=INVESTED_SHEET_NAME)
    except Exception as exc:
        print(f"Error reading Excel file {path}: {exc}", file=sys.stderr)
        return set()

    # Locate the columns by header name (case-insensitive), like sector_status.py does.
    headers = {str(col).strip().casefold(): col for col in df.columns}
    if "symbol" not in headers:
        print(f"Column 'Symbol' not found in sheet '{INVESTED_SHEET_NAME}' of {path}. Aborting.", file=sys.stderr)
        return set()
    if "invested" not in headers:
        print(f"Column 'Invested' not found in sheet '{INVESTED_SHEET_NAME}' of {path}. Aborting.", file=sys.stderr)
        return set()

    symbol_col = headers["symbol"]
    invested_col = headers["invested"]

    invested_symbols = set()
    for _, row in df.iterrows():
        raw_symbol = row.get(symbol_col)
        value = row.get(invested_col)
        symbol = str(raw_symbol or "").strip().upper()
        if not symbol:
            continue
        if value is True or (isinstance(value, str) and value.strip().casefold() in {"true", "1", "yes"}):
            invested_symbols.add(symbol)
    return invested_symbols


def latest_status(symbol: str, timeframe: str = "4h") -> str:
    """
    Run long_indicator.run_for_symbol for `symbol` on the given `timeframe`
    and return the most recent (last row) value of the `stock_status` column.
    """
    result = run_for_symbol(symbol, timeframe=timeframe)
    return result.iloc[-1]["stock_status"]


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

    if args.symbols:
        symbols_to_check = args.symbols
    else:
        symbols_to_check = load_invested_from_xlsx()

    buy_or_strong = []
    errors = []
    for sym in symbols_to_check:
        print(f"Analyzing {sym}...", end="\n", flush=True)
        try:
            status = latest_status(sym, args.timeframe)
        except Exception as exc:
            errors.append((sym, str(exc)))
            continue
        if status in (STATUS_BUY, STATUS_STRONG_BUY):
            buy_or_strong.append((sym, status))
    if errors:
        print("Errors while analyzing some symbols:")
        for sym, err in errors:
            print(f"  {sym}: {err}")

    if buy_or_strong:
        print(f"Stocks with BUY or STRONG_BUY status ({args.timeframe} timeframe):\n")
        for sym, st in buy_or_strong:
            print(f"  {sym}: {st}")
    else:
        print("No stocks found with BUY or STRONG_BUY status.")

    if args.csv:
        import csv

        with open(args.csv, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["symbol", "status"])
            for sym, st in buy_or_strong:
                writer.writerow([sym, st])
        print(f"\nResults written to {args.csv}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
