#!/usr/bin/env python3
"""
short_indicator.py
================
Python 3 port of the TradingView Pine v6 "Relative Strength Index" indicator
with these settings:

    RSI length          : 14
    Source              : close
    Smoothing type      : SMA
    Smoothing length    : 14

Output columns (printed to the console)
---------------------------------------
    date             bar timestamp
    close            close price
    rsi              RSI(14), Wilder's RMA (identical to Pine's ta.rma logic)
    rsi_sma          SMA(14) of the RSI  (the yellow "RSI-based MA" line)
    9ema_dist        % distance of close from EMA(9)   = (close - EMA9)  / EMA9  * 100
    20ema_dist       % distance of close from EMA(20)  = (close - EMA20) / EMA20 * 100
    rsi_above_sma    True if RSI >= 60 and > its smoothing line, else False

Usage
-----
    python short_indicator.py KOPRAN                 # 1d timeframe (default), last 10 bars
    python short_indicator.py KOPRAN -t 4h           # 4-hour
    python short_indicator.py KOPRAN.NS -n 30        # daily, last 30 bars
    python short_indicator.py KOPRAN -t 1h --all     # whole history

Supported timeframes: 1h, 4h, 1d, 1wk
Data source: yfinance (NSE symbols, ".NS" suffix added automatically).
"""

from __future__ import annotations

import argparse
import sys

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------- #
# Settings (match the TradingView indicator settings)
# --------------------------------------------------------------------------- #
RSI_LENGTH = 14
SMOOTHING_LENGTH = 14          # type = SMA
EMA_FAST = 9
EMA_SLOW = 20
DEFAULT_TIMEFRAME = "1d"
SUPPORTED_TIMEFRAMES = ("1h", "4h", "1d", "1wk")

# NSE cash session opens at 09:15 IST; TradingView's 4h bars start at 09:15
# and 13:15, so the 4h resample is anchored to 09:15.
NSE_TZ = "Asia/Kolkata"
NSE_OPEN_OFFSET = "9h15min"


# --------------------------------------------------------------------------- #
# Indicator maths
# --------------------------------------------------------------------------- #
def rma(values: pd.Series, length: int) -> pd.Series:
    """
    Pine's ta.rma (Wilder's moving average): alpha = 1/length.
    Seeded with the SMA of the first `length` valid values, then
        rma[i] = (rma[i-1] * (length - 1) + x[i]) / length
    Values before the seed are NaN.
    """
    x = values.to_numpy(dtype=float)
    out = np.full(len(x), np.nan)

    valid_idx = np.flatnonzero(~np.isnan(x))
    if len(valid_idx) < length:
        return pd.Series(out, index=values.index)

    first = valid_idx[0]
    seed_pos = first + length - 1
    out[seed_pos] = x[first:seed_pos + 1].mean()
    for i in range(seed_pos + 1, len(x)):
        out[i] = (out[i - 1] * (length - 1) + x[i]) / length
    return pd.Series(out, index=values.index)


def compute_rsi(close: pd.Series, length: int = RSI_LENGTH) -> pd.Series:
    """RSI exactly as written in the Pine script."""
    change = close.diff()
    up = rma(change.clip(lower=0.0), length)
    down = rma((-change).clip(lower=0.0), length)

    rsi = 100.0 - (100.0 / (1.0 + up / down))
    # Pine: down == 0 ? 100 : up == 0 ? 0 : formula   (order matters)
    rsi = rsi.where(~(up == 0), 0.0)
    rsi = rsi.where(~(down == 0), 100.0)
    rsi = rsi.where(up.notna() & down.notna())
    return rsi


def compute_ema(close: pd.Series, length: int) -> pd.Series:
    """Pine's ta.ema: alpha = 2/(length+1), seeded with the first value."""
    return close.ewm(span=length, adjust=False).mean()


def build_indicator_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Takes an OHLC frame (needs 'Close') and returns the output frame."""
    close = df["Close"].astype(float)

    rsi = compute_rsi(close, RSI_LENGTH)
    rsi_sma = rsi.rolling(SMOOTHING_LENGTH).mean()      # ta.sma(rsi, 14)
    ema9 = compute_ema(close, EMA_FAST)
    ema20 = compute_ema(close, EMA_SLOW)

    out = pd.DataFrame(index=df.index)
    out["close"] = close
    out["rsi"] = rsi
    out["rsi_sma"] = rsi_sma
    out["9ema_dist"] = (close - ema9) / ema9 * 100.0
    out["20ema_dist"] = (close - ema20) / ema20 * 100.0
    out["rsi_above_sma"] = ((rsi >= 60) & (rsi > rsi_sma)).where(
        rsi.notna() & rsi_sma.notna()
    )
    return out


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #
def normalise_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    if s.endswith(".NS") or s.endswith(".BO") or s.startswith("^"):
        return s
    return s + ".NS"


def resample_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Build NSE 4h bars (09:15-13:15, 13:15-close) from 1h bars."""
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in df_1h.columns:
        agg["Volume"] = "sum"
    out = df_1h.resample("4h", offset=NSE_OPEN_OFFSET).agg(agg)
    return out.dropna(subset=["Open", "Close"])


def load_data(symbol: str, timeframe: str) -> pd.DataFrame:
    import yfinance as yf

    ticker = normalise_symbol(symbol)
    if timeframe in ("1h", "4h"):
        interval, period = "1h", "730d"
    elif timeframe == "1d":
        interval, period = "1d", "max"
    else:  # 1wk
        interval, period = "1wk", "max"

    df = yf.download(
        ticker, period=period, interval=interval,
        auto_adjust=False, progress=False, threads=False,
    )
    if df is None or df.empty:
        raise ValueError(f"No data returned for {ticker} ({timeframe}).")

    if isinstance(df.columns, pd.MultiIndex):       # newer yfinance versions
        df.columns = df.columns.get_level_values(0)
    df = df.loc[:, ~df.columns.duplicated()]
    df = df.dropna(subset=["Close"])

    if interval == "1h":
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        df.index = df.index.tz_convert(NSE_TZ)
        if timeframe == "4h":
            df = resample_4h(df)
    else:
        if getattr(df.index, "tz", None) is not None:
            df.index = df.index.tz_localize(None)

    return df.sort_index()


# --------------------------------------------------------------------------- #
# Presentation
# --------------------------------------------------------------------------- #
def format_for_print(frame: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    out = frame.copy()
    fmt = "%Y-%m-%d %H:%M" if timeframe in ("1h", "4h") else "%Y-%m-%d"
    out.index = out.index.strftime(fmt)
    out.index.name = "date"
    for col in ("close", "rsi", "rsi_sma", "9ema_dist", "20ema_dist"):
        out[col] = out[col].round(2)
    out["rsi_above_sma"] = out["rsi_above_sma"].map({True: "True", False: "False"}).fillna("NaN")
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="RSI(14) + SMA(14) smoothing for an NSE stock.")
    p.add_argument("symbol", help="NSE symbol, e.g. KOPRAN or KOPRAN.NS")
    p.add_argument("-t", "--timeframe", default=DEFAULT_TIMEFRAME,
                   choices=SUPPORTED_TIMEFRAMES,
                   help=f"bar timeframe (default {DEFAULT_TIMEFRAME})")
    p.add_argument("-n", "--rows", type=int, default=10,
                   help="number of latest bars to print (default 10)")
    p.add_argument("--all", action="store_true", help="print the whole history")
    args = p.parse_args(argv)

    try:
        df = load_data(args.symbol, args.timeframe)
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    result = build_indicator_frame(df).dropna(subset=["rsi_sma"])
    if result.empty:
        print("Not enough data to compute RSI and its smoothing line.", file=sys.stderr)
        return 1

    if not args.all:
        result = result.tail(max(1, args.rows))

    pd.set_option("display.width", 200)
    pd.set_option("display.max_rows", None)
    print(format_for_print(result, args.timeframe).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
