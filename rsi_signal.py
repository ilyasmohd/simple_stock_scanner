#!/usr/bin/env python3
"""
rsi_signal.py
=============

Print date, timeframe, close, rsi_50, rsi_50_sma and direction
for a stock, bar by bar, on any timeframe. rsi_50 is RSI(50) and rsi_50_sma is an SMA(50) of
that RSI.
The direction column (last) is "up" when rsi_50 is above rsi_50_sma, "down" when below, and "-"
while there is not yet enough history.

    python rsi_signal.py BOSCHLTD
    python rsi_signal.py AZAD -t 4h --days 45
    python rsi_signal.py AZAD -t 1wk --bars 26
    python rsi_signal.py AZAD --long-rsi-length 50 --long-ma-length 50
"""

from __future__ import annotations

import argparse
import sys
import warnings
from typing import Optional

import numpy as np
import pandas as pd

from long_indicator import (
    DATE_ONLY_TIMEFRAMES,
    fetch_ohlcv,
    normalize_timeframe,
)

DEFAULT_DAYS = {"1wk": 182, "1mo": 730}
FALLBACK_DAYS = 30
LONG_RSI_LENGTH = 50
LONG_MA_LENGTH = 50
COLUMNS = ["date", "timeframe", "close", "rsi_50", "rsi_50_sma", "direction"]


def _rma(series: pd.Series, length: int) -> pd.Series:
    """Pine ta.rma: Wilder smoothing seeded with the SMA of the first `length` values."""
    values = series.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < length:
        return pd.Series(out, index=series.index)
    start = valid[0] + length - 1
    out[start] = values[valid[0]:start + 1].mean()
    for i in range(start + 1, len(values)):
        out[i] = (out[i - 1] * (length - 1) + values[i]) / length
    return pd.Series(out, index=series.index)


def rsi(close: pd.Series, length: int) -> pd.Series:
    change = close.diff()
    up = _rma(change.clip(lower=0.0), length)
    down = _rma((-change).clip(lower=0.0), length)
    value = 100.0 - 100.0 / (1.0 + up / down)
    value = value.where(down != 0, 100.0)
    return value.where(up != 0, 0.0).where(up.notna() & down.notna())


def build_table(
    symbol: str,
    timeframe: str,
    days: Optional[int] = None,
    bars: Optional[int] = None,
    long_rsi_length: int = LONG_RSI_LENGTH,
    long_ma_length: int = LONG_MA_LENGTH,
) -> pd.DataFrame:
    tf = normalize_timeframe(timeframe)
    ohlcv = fetch_ohlcv(symbol, tf)
    if ohlcv.empty:
        raise ValueError(f"No data returned for {symbol} ({tf}).")

    close = ohlcv["close"].astype(float)
    long_rsi_line = rsi(close, long_rsi_length)
    frame = pd.DataFrame({
        "close": close,
        "rsi_50": long_rsi_line,
        "rsi_50_sma": long_rsi_line.rolling(long_ma_length).mean(),
    })

    if bars:
        frame = frame.iloc[-bars:]
    else:
        window = days or DEFAULT_DAYS.get(tf, FALLBACK_DAYS)
        frame = frame[frame.index >= frame.index[-1] - pd.Timedelta(days=window)]

    date_format = "%Y-%m-%d" if tf in DATE_ONLY_TIMEFRAMES else "%Y-%m-%d %H:%M"
    up = frame["rsi_50"] > frame["rsi_50_sma"]
    return pd.DataFrame({
        "date": [pd.Timestamp(stamp).strftime(date_format) for stamp in frame.index],
        "timeframe": tf,
        "close": frame["close"].round(2).to_numpy(),
        "rsi_50": frame["rsi_50"].round(2).to_numpy(),
        "rsi_50_sma": frame["rsi_50_sma"].round(2).to_numpy(),
        "direction": np.where(
            frame["rsi_50"].isna() | frame["rsi_50_sma"].isna(), "-", np.where(up, "up", "down")
        ),
    }, columns=COLUMNS)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Date, close, RSI(50), its SMA and direction for a stock.")
    p.add_argument("symbol", help="Stock, e.g. AZAD or NSE:AZAD")
    p.add_argument("--timeframe", "-t", default="1d", help="4h, 1d, 1wk, ... (default 1d)")
    p.add_argument("--days", type=int, help="Calendar days to show (default 30; 182 for 1wk)")
    p.add_argument("--bars", type=int, help="Show the last N bars instead of a day window")
    p.add_argument("--long-rsi-length", type=int, default=LONG_RSI_LENGTH, help="Second RSI length (default 50)")
    p.add_argument("--long-ma-length", type=int, default=LONG_MA_LENGTH, help="SMA length of the second RSI (default 50)")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    warnings.filterwarnings("ignore")
    symbol = args.symbol if ":" in args.symbol else f"NSE:{args.symbol.upper()}"
    try:
        table = build_table(
            symbol, args.timeframe, args.days, args.bars,
            args.long_rsi_length, args.long_ma_length,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"{symbol}  timeframe={normalize_timeframe(args.timeframe)}")
    print(table.to_string(index=False, na_rep="-"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
