"""Write NSE symbols with a bullish EMA Angle Meter reading to a CSV file."""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from ema_angle_meter import get_angle_history


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT = PROJECT_ROOT / "masterdata_excels" / "EQUITY_L.csv"
DEFAULT_OUTPUT = PROJECT_ROOT / "daily_nse_scans_alerts" / "ema_angle_bullish.csv"
OUTPUT_COLUMNS = ["SYMBOL", "NAME OF COMPANY"]


def load_master_symbols(input_path: Path) -> pd.DataFrame:
    """Load unique symbols and company names from the NSE equity master CSV."""
    master = pd.read_csv(input_path, encoding="utf-8-sig", dtype={"SYMBOL": "string"})
    master.columns = [str(column).strip() for column in master.columns]
    if "SYMBOL" not in master.columns:
        raise ValueError("EQUITY_L.csv must contain a SYMBOL column")
    if "NAME OF COMPANY" not in master.columns:
        master["NAME OF COMPANY"] = ""

    master = master[["SYMBOL", "NAME OF COMPANY"]].dropna(subset=["SYMBOL"]).copy()
    master["SYMBOL"] = master["SYMBOL"].astype(str).str.strip().str.upper()
    master["NAME OF COMPANY"] = (
        master["NAME OF COMPANY"].fillna("").astype(str).str.strip()
    )
    master = master[master["SYMBOL"] != ""].drop_duplicates(subset=["SYMBOL"])
    return master.reset_index(drop=True)


def scan_symbols(
    master: pd.DataFrame,
    interval: str = "1d",
    bars: int = 120,
) -> list[dict[str, str]]:
    """Return master-list rows whose latest EMA Angle Meter trend is bullish."""
    if bars < 1:
        raise ValueError("bars must be >= 1")

    matches = []
    total = len(master)
    for position, row in master.iterrows():
        symbol = row["SYMBOL"]
        try:
            history = get_angle_history(symbol, bars=bars, interval=interval)
            if history.empty:
                raise ValueError("No indicator history returned")
            trend = str(history["trend"].iloc[-1])
        except Exception as error:
            print(f"[{position + 1}/{total}] {symbol}: skipped ({error})")
            continue

        print(f"[{position + 1}/{total}] {symbol}: {trend}")
        if trend == "BULLISH":
            matches.append(
                {
                    "SYMBOL": symbol,
                    "NAME OF COMPANY": row["NAME OF COMPANY"],
                }
            )
    return matches


def save_matches(matches: list[dict[str, str]], output_path: Path) -> None:
    """Save bullish symbols and company names to a CSV file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(matches, columns=OUTPUT_COLUMNS).to_csv(output_path, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scan NSE symbols for a bullish EMA Angle Meter trend."
    )
    parser.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT, help="Path to EQUITY_L.csv"
    )
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="Path for the results CSV"
    )
    parser.add_argument(
        "--interval", default="4h", help="Bar interval to scan (default: 4h)"
    )
    parser.add_argument(
        "--bars", type=int, default=120, help="Indicator history bars (default: 120)"
    )
    args = parser.parse_args()

    master = load_master_symbols(args.input)
    matches = scan_symbols(master, interval=args.interval, bars=args.bars)
    save_matches(matches, args.output)
    print(f"Saved {len(matches)} bullish symbols to {args.output}")


if __name__ == "__main__":
    main()
