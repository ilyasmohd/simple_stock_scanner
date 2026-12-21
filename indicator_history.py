#!/usr/bin/env python3
"""
indicator_history.py
====================

Print the Speed Score and the Long Indicator (stock_status) side by side for a
stock, bar by bar, on any timeframe.

    python indicator_history.py AZAD
    python indicator_history.py BOSCHLTD --timeframe 1d
    python indicator_history.py NSE:AZAD -t 4h --days 45
    python indicator_history.py AZAD -t 1w --bars 26

Volume columns (a bar is UP when it closes above the previous bar's close, DOWN when below):

    bar_dir_and_vol    direction of this bar and its volume relative to the average
                       volume of the 20 bars before it, e.g. "UP 3.9x" = rising bar on
                       3.9 times the usual volume, "DOWN 0.5x" = falling bar on light volume
    up_vol_pct_20bar   share of the last 20 bars' volume that traded on UP bars (the rest
                       traded on DOWN bars): above 50 buyers dominate, below 50 sellers do

Each row is calculated using only the bars up to that row, so it matches what the
scanner would have shown on that bar. The last bar may still be forming while the
market is open, which makes its volume look low.
"""

from __future__ import annotations

import argparse
import sys
import warnings
from typing import Optional

import pandas as pd

from long_indicator import DATE_ONLY_TIMEFRAMES, normalize_timeframe, run_for_symbol
from speed_score import compute_speed_score

DEFAULT_DAYS = {"1wk": 182, "1mo": 730}
FALLBACK_DAYS = 30
VOLUME_WINDOW = 20
COLUMNS = ["date", "close", "speed", "long_indicator", "bar_dir_and_vol", "up_vol_pct_20bar"]


def build_history(
    symbol: str,
    timeframe: str,
    days: Optional[int] = None,
    bars: Optional[int] = None,
) -> pd.DataFrame:
    tf = normalize_timeframe(timeframe)
    result = run_for_symbol(symbol, timeframe=tf)
    ohlcv = result.attrs["base_ohlcv"]
    if result.empty:
        raise ValueError(f"No data returned for {symbol} ({tf}).")

    if bars:
        index = result.index[-bars:]
    else:
        window = days or DEFAULT_DAYS.get(tf, FALLBACK_DAYS)
        index = result.index[result.index >= result.index[-1] - pd.Timedelta(days=window)]

    date_format = "%Y-%m-%d" if tf in DATE_ONLY_TIMEFRAMES else "%Y-%m-%d %H:%M"
    close = ohlcv["close"].astype(float)
    volume = ohlcv["volume"].astype(float) if "volume" in ohlcv.columns else None
    if volume is not None:
        change = close.diff()
        up_volume = volume.where(change > 0, 0.0).rolling(VOLUME_WINDOW).sum()
        down_volume = volume.where(change < 0, 0.0).rolling(VOLUME_WINDOW).sum()
        up_share = 100.0 * up_volume / (up_volume + down_volume).replace(0.0, float("nan"))
        previous_average = volume.shift(1).rolling(VOLUME_WINDOW).mean()

    rows = []
    for stamp in index:
        speed = compute_speed_score(ohlcv.loc[:stamp])
        bar_volume = share = None
        if volume is not None:
            average = previous_average.loc[stamp]
            if pd.notna(average) and average > 0 and pd.notna(change.loc[stamp]):
                direction = "UP" if change.loc[stamp] > 0 else "DOWN" if change.loc[stamp] < 0 else "FLAT"
                bar_volume = f"{direction} {volume.loc[stamp] / average:.1f}x"
            if pd.notna(up_share.loc[stamp]):
                share = round(float(up_share.loc[stamp]))
        rows.append({
            "date": pd.Timestamp(stamp).strftime(date_format),
            "close": round(float(close.loc[stamp]), 2),
            "speed": speed["score"] if speed else None,
            "long_indicator": result.loc[stamp, "stock_status"] or "",
            "bar_dir_and_vol": bar_volume,
            "up_vol_pct_20bar": share,
        })
    return pd.DataFrame(rows, columns=COLUMNS)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Speed score and long indicator side by side.")
    p.add_argument("symbol", help="Stock, e.g. AZAD or NSE:AZAD")
    p.add_argument("--timeframe", "-t", default="1d", help="4h, 1d, 1w, ... (default 1d)")
    p.add_argument("--days", type=int, help="Calendar days to show (default 30; 182 for 1w)")
    p.add_argument("--bars", type=int, help="Show the last N bars instead of a day window")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    warnings.filterwarnings("ignore")
    symbol = args.symbol if ":" in args.symbol else f"NSE:{args.symbol.upper()}"
    try:
        table = build_history(symbol, args.timeframe, args.days, args.bars)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"{symbol}  timeframe={normalize_timeframe(args.timeframe)}")
    print(table.to_string(index=False, na_rep="-"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
