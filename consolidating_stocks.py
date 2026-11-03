"""Find NSE stocks showing accumulation signals in their latest daily bar."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT = PROJECT_ROOT / "masterdata_excels" / "EQUITY_L.csv"
OUTPUT_DIR = PROJECT_ROOT / "daily_nse_scans_alerts"
DEFAULT_PERIOD = "1y"
MARKET_CAP_LIMIT_INR = 1_000 * 10_000_000
UNAVAILABLE = "Unavailable"
MARKET_CAP_CATEGORIES = ["Large Cap", "Mid Cap", "Small Cap"]
OUTPUT_COLUMNS = [
    "Symbol",
    "Name of Company",
    "Market Cap Category",
    "Sector",
    "Industry",
    "Market Cap (INR Cr)",
    "Date",
    "Close",
    "RSI",
    "CMF",
    "Score",
    "Accumulation Buy",
]


def load_master_symbols(input_path: Path) -> pd.DataFrame:
    """Load unique NSE symbols and company names from the equity master CSV."""
    master = pd.read_csv(input_path, encoding="utf-8-sig")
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


def metadata_text(value: object) -> str:
    """Return a trimmed metadata string or the report's unavailable marker."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return UNAVAILABLE


def analyze_accumulation_scoring(
    ticker_symbol: str,
    period: str = DEFAULT_PERIOD,
    ticker: yf.Ticker | None = None,
) -> pd.DataFrame | None:
    """Calculate accumulation indicators and scores for one ticker."""
    if ticker is None:
        ticker = yf.Ticker(ticker_symbol)
    df = ticker.history(period=period, interval="1d")

    if df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    required_columns = {"Close", "High", "Low", "Volume"}
    missing_columns = required_columns.difference(df.columns)
    if missing_columns:
        missing = ", ".join(sorted(missing_columns))
        raise ValueError(f"daily history is missing columns: {missing}")

    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()

    price_change = df["Close"].diff()
    direction = np.where(price_change > 0, 1, np.where(price_change < 0, -1, 0))
    df["OBV"] = (df["Volume"] * direction).cumsum()
    df["OBV_EMA"] = df["OBV"].ewm(span=10, adjust=False).mean()

    cmf_period = 20
    high_low_range = (df["High"] - df["Low"]).replace(0, np.nan)
    df["MF_Multiplier"] = (
        (df["Close"] - df["Low"]) - (df["High"] - df["Close"])
    ) / high_low_range
    df["MF_Volume"] = df["MF_Multiplier"].fillna(0) * df["Volume"]
    df["CMF"] = df["MF_Volume"].rolling(window=cmf_period).sum() / df[
        "Volume"
    ].rolling(window=cmf_period).sum()

    delta = df["Close"].diff()
    gain = delta.where(delta > 0, 0).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI"] = (100 - (100 / (1 + rs))).fillna(50)

    df["Score"] = 0
    df["Score"] += np.where((df["CMF"] > 0) | (df["CMF"].diff(3) > 0), 30, 0)
    df["Score"] += np.where(df["OBV"] >= df["OBV_EMA"], 25, 0)
    df["Score"] += np.where((df["RSI"] > 35) & (df["RSI"] < 60), 25, 0)
    df["Score"] += np.where(df["Close"] <= df["EMA_21"] * 1.03, 20, 0)
    df["Accumulation_Buy"] = df["Score"] >= 70

    return df[["Close", "RSI", "CMF", "Score", "Accumulation_Buy"]]


def scan_symbols(
    master: pd.DataFrame, period: str, limit: int = 0
) -> list[dict[str, str | float | int | bool | None]]:
    """Rank the master universe by market cap, then scan eligible stocks."""
    if limit > 0:
        master = master.head(limit)

    metadata_by_symbol = {}
    total = len(master)
    for position, (_, row) in enumerate(master.iterrows(), start=1):
        symbol = row["SYMBOL"]
        ticker_symbol = symbol if symbol.endswith(".NS") else f"{symbol}.NS"
        try:
            ticker = yf.Ticker(ticker_symbol)
            info = ticker.info
            if not isinstance(info, dict):
                info = {}
            raw_market_cap = pd.to_numeric(info.get("marketCap"), errors="coerce")
            market_cap = (
                float(raw_market_cap)
                if pd.notna(raw_market_cap) and raw_market_cap > 0
                else None
            )
            if market_cap is None:
                print(f"[{position}/{total}] {symbol}: SKIP: market cap unavailable")
                continue
            metadata_by_symbol[symbol] = {
                "ticker_symbol": ticker_symbol,
                "ticker": ticker,
                "info": info,
                "market_cap": market_cap,
                "company_name": row["NAME OF COMPANY"],
            }
        except Exception as error:
            print(f"[{position}/{total}] {symbol}: SKIP: market cap unavailable: {error}")

    ranked_symbols = sorted(
        metadata_by_symbol,
        key=lambda symbol: (-metadata_by_symbol[symbol]["market_cap"], symbol),
    )
    category_by_symbol = {
        symbol: (
            "Large Cap"
            if rank <= 100
            else "Mid Cap"
            if rank <= 250
            else "Small Cap"
        )
        for rank, symbol in enumerate(ranked_symbols, start=1)
    }

    matches = []
    eligible_symbols = [
        symbol
        for symbol in ranked_symbols
        if metadata_by_symbol[symbol]["market_cap"] > MARKET_CAP_LIMIT_INR
    ]
    eligible_total = len(eligible_symbols)
    for position, symbol in enumerate(eligible_symbols, start=1):
        metadata = metadata_by_symbol[symbol]
        market_cap = metadata["market_cap"]
        info = metadata["info"]
        try:
            scored = analyze_accumulation_scoring(
                metadata["ticker_symbol"], period, metadata["ticker"]
            )
            if scored is None:
                print(
                    f"[{position}/{eligible_total}] {symbol}: "
                    "SKIP: no daily history"
                )
                continue

            latest = scored.iloc[-1]
            if not bool(latest["Accumulation_Buy"]):
                print(
                    f"[{position}/{eligible_total}] {symbol}: "
                    "no accumulation signal"
                )
                continue

            matches.append(
                {
                    "Symbol": symbol.removesuffix(".NS"),
                    "Name of Company": metadata["company_name"],
                    "Market Cap Category": category_by_symbol[symbol],
                    "Sector": metadata_text(info.get("sector")),
                    "Industry": metadata_text(info.get("industry")),
                    "Market Cap (INR Cr)": round(market_cap / 10_000_000, 2),
                    "Date": scored.index[-1].strftime("%Y-%m-%d"),
                    "Close": round(float(latest["Close"]), 2),
                    "RSI": round(float(latest["RSI"]), 2),
                    "CMF": round(float(latest["CMF"]), 4)
                    if pd.notna(latest["CMF"])
                    else None,
                    "Score": int(latest["Score"]),
                    "Accumulation Buy": True,
                }
            )
            print(f"[{position}/{eligible_total}] {symbol}: accumulation signal")
        except Exception as error:
            print(f"[{position}/{eligible_total}] {symbol}: SKIP: {error}")

    return matches


def save_matches(
    matches: list[dict[str, str | float | int | bool | None]],
    output_path: Path,
) -> None:
    """Write cap-category worksheets and a sector ranking per category."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    stocks = pd.DataFrame(matches, columns=OUTPUT_COLUMNS)
    sector_rankings = []
    for category in MARKET_CAP_CATEGORIES:
        category_sectors = (
            stocks.loc[
                (stocks["Market Cap Category"] == category)
                & (stocks["Sector"] != UNAVAILABLE)
            ]
            .groupby("Sector")
            .size()
            .rename("Buy Signals")
            .reset_index()
            .sort_values(["Buy Signals", "Sector"], ascending=[False, True])
            .reset_index(drop=True)
        )
        category_sectors.insert(0, "Rank", range(1, len(category_sectors) + 1))
        category_sectors.insert(0, "Market Cap Category", category)
        sector_rankings.append(category_sectors)

    sector_ranking = pd.concat(sector_rankings, ignore_index=True)

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for category in MARKET_CAP_CATEGORIES:
            category_stocks = stocks.loc[
                stocks["Market Cap Category"] == category
            ].copy()
            category_stocks.to_excel(
                writer,
                sheet_name=category,
                index=False,
            )
        sector_ranking.to_excel(writer, sheet_name="Sector Ranking", index=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scan NSE stocks for daily accumulation signals."
    )
    parser.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT, help="Path to EQUITY_L.csv"
    )
    parser.add_argument(
        "--period", default=DEFAULT_PERIOD, help="Yahoo Finance daily history period"
    )
    parser.add_argument(
        "--limit", type=int, default=0, help="Optional symbol limit for testing (0 = all)"
    )
    parser.add_argument(
        "--scan-date",
        type=date.fromisoformat,
        default=date.today(),
        help="Date for the output filename (YYYY-MM-DD)",
    )
    args = parser.parse_args()

    master = load_master_symbols(args.input)
    matches = scan_symbols(master, args.period, args.limit)
    output_path = OUTPUT_DIR / f"accumulation_stocks_{args.scan_date:%Y-%m-%d}.xlsx"
    save_matches(matches, output_path)
    print(f"Saved {len(matches)} qualifying stocks to {output_path}")


if __name__ == "__main__":
    main()
