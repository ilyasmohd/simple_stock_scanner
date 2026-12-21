#!/usr/bin/env python3
"""
rsi_signal.py
=============

Print date, close, RSI and its smoothing line (SMA) for a stock, bar by bar, on any
timeframe. Matches the TradingView RSI defaults: RSI(14) with an SMA(14) of the RSI.
The direction column is "up" when rsi_50 is above rsi_50_sma, otherwise "down".
rsi_50 and rsi_50_sma are the same calculation with length 50 for both the RSI and its SMA.

    python rsi_signal.py BOSCHLTD
    python rsi_signal.py AZAD -t 4h --days 45
    python rsi_signal.py AZAD -t 1wk --bars 26
    python rsi_signal.py AZAD --rsi-length 14 --ma-length 14
"""

from __future__ import annotations

import argparse
import sys
import warnings
from typing import Optional

import numpy as np
import pandas as pd

from long_indicator import DATE_ONLY_TIMEFRAMES, fetch_ohlcv, normalize_timeframe

RSI_LENGTH = 14
MA_LENGTH = 14
DEFAULT_DAYS = {"1wk": 182, "1mo": 730}
FALLBACK_DAYS = 30
LONG_RSI_LENGTH = 50
LONG_MA_LENGTH = 50
COLUMNS = ["date", "timeframe", "close", "rsi", "rsi_sma", "direction", "rsi_50", "rsi_50_sma"]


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


def rsi(close: pd.Series, length: int = RSI_LENGTH) -> pd.Series:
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
    rsi_length: int = RSI_LENGTH,
    ma_length: int = MA_LENGTH,
    long_rsi_length: int = LONG_RSI_LENGTH,
    long_ma_length: int = LONG_MA_LENGTH,
) -> pd.DataFrame:
    tf = normalize_timeframe(timeframe)
    ohlcv = fetch_ohlcv(symbol, tf)
    if ohlcv.empty:
        raise ValueError(f"No data returned for {symbol} ({tf}).")

    close = ohlcv["close"].astype(float)
    rsi_line = rsi(close, rsi_length)
    long_rsi_line = rsi(close, long_rsi_length)
    frame = pd.DataFrame({
        "close": close,
        "rsi": rsi_line,
        "rsi_sma": rsi_line.rolling(ma_length).mean(),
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
        "rsi": frame["rsi"].round(2).to_numpy(),
        "rsi_sma": frame["rsi_sma"].round(2).to_numpy(),
        "direction": np.where(up, "up", "down"),
        "rsi_50": frame["rsi_50"].round(2).to_numpy(),
        "rsi_50_sma": frame["rsi_50_sma"].round(2).to_numpy(),
    }, columns=COLUMNS)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Date, close, RSI and RSI smoothing line for a stock.")
    p.add_argument("symbol", help="Stock, e.g. AZAD or NSE:AZAD")
    p.add_argument("--timeframe", "-t", default="1d", help="4h, 1d, 1wk, ... (default 1d)")
    p.add_argument("--days", type=int, help="Calendar days to show (default 30; 182 for 1wk)")
    p.add_argument("--bars", type=int, help="Show the last N bars instead of a day window")
    p.add_argument("--rsi-length", type=int, default=RSI_LENGTH, help="RSI length (default 14)")
    p.add_argument("--ma-length", type=int, default=MA_LENGTH, help="SMA length of the RSI (default 14)")
    p.add_argument("--long-rsi-length", type=int, default=LONG_RSI_LENGTH, help="Second RSI length (default 50)")
    p.add_argument("--long-ma-length", type=int, default=LONG_MA_LENGTH, help="SMA length of the second RSI (default 50)")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    warnings.filterwarnings("ignore")
    symbol = args.symbol if ":" in args.symbol else f"NSE:{args.symbol.upper()}"
    try:
        table = build_table(
            symbol, args.timeframe, args.days, args.bars, args.rsi_length, args.ma_length,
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
