#!/usr/bin/env python3
"""
Supertrend  --  Python 3 port of the TradingView Pine Script v6 indicator

    //@version=6
    indicator("Supertrend", overlay = true, timeframe = "", timeframe_gaps = true)
    atrPeriod = input.int(10,    "ATR Length", minval = 1)
    factor    = input.float(3.0, "Factor",     minval = 0.01, step = 0.01)
    [supertrend, direction] = ta.supertrend(factor, atrPeriod)
    ...

The calculation is a bar-by-bar transcription of Pine's built-in
``ta.supertrend`` (documented reference implementation):

    src        = hl2
    atr        = ta.atr(atrPeriod)              # RMA of true range
    upperBand  = src + factor * atr
    lowerBand  = src - factor * atr
    prevLower  = nz(lowerBand[1]);  prevUpper = nz(upperBand[1])
    lowerBand := lowerBand > prevLower or close[1] < prevLower ? lowerBand : prevLower
    upperBand := upperBand < prevUpper or close[1] > prevUpper ? upperBand : prevUpper
    if na(atr[1])                    direction := 1
    else if prevSuperTrend == prevUpper
                                     direction := close > upperBand ? -1 : 1
    else                             direction := close < lowerBand ?  1 : -1
    superTrend := direction == -1 ? lowerBand : upperBand

direction:  -1 = UPTREND (green, line under price)
             1 = DOWNTREND (red, line over price)

Output columns added by ``supertrend()``:
    supertrend     the Supertrend line (NaN on the first bar and during ATR warm-up,
                   exactly like Pine's  ``barstate.isfirst ? na : supertrend``)
    direction      -1 / 1 as above
    trend          "UP" / "DOWN" ("" during warm-up)
    up_trend       supertrend where direction < 0 else NaN   (green plot)
    down_trend     supertrend where direction > 0 else NaN   (red plot)
    body_middle    (open + close) / 2, NaN on the first bar
    down_to_up     alert "Downtrend to Uptrend"  : direction[1] > direction
    up_to_down     alert "Uptrend to Downtrend"  : direction[1] < direction
    trend_change   alert "Trend Change"          : direction[1] != direction
    signal         "BUY" on down_to_up, "SELL" on up_to_down, else ""

Usage examples
    python supertrend.py KOPRAN                       # 1d (default), NSE (.NS added)
    python supertrend.py KOPRAN --timeframe 4h
    python supertrend.py KOPRAN --timeframe 4h --atr-period 10 --factor 3.0 --rows 50
    python supertrend.py --csv ohlc.csv               # local OHLC CSV (timeframe ignored)

Library usage
    from supertrend import supertrend, fetch_ohlc
    df  = fetch_ohlc("KOPRAN", timeframe="4h")
    out = supertrend(df, atr_period=10, factor=3.0)

Requires: Python 3.8+, numpy, pandas.  yfinance only for the built-in downloader.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------- #
# Defaults (mirror the Pine inputs)
# --------------------------------------------------------------------------- #
DEFAULT_ATR_PERIOD = 10
DEFAULT_FACTOR = 3.0
DEFAULT_TIMEFRAME = "1d"

# NSE cash session opens 09:15 IST; used to anchor multi-hour bars (e.g. 4h).
NSE_SESSION_OFFSET = "9h15min"

# Timeframes yfinance serves natively  ->  yfinance interval string
_NATIVE_INTERVALS = {
    "1m": "1m", "2m": "2m", "5m": "5m", "15m": "15m", "30m": "30m",
    "60m": "60m", "1h": "60m", "90m": "90m",
    "1d": "1d", "1wk": "1wk", "1w": "1wk", "1mo": "1mo",
}
# Safe default look-back per interval (yfinance intraday history limits)
_DEFAULT_PERIOD = {
    "1m": "7d", "2m": "55d", "5m": "55d", "15m": "55d", "30m": "55d",
    "90m": "55d", "60m": "700d",
}


# --------------------------------------------------------------------------- #
# Core calculation
# --------------------------------------------------------------------------- #
def _atr_rma(high: np.ndarray, low: np.ndarray, close: np.ndarray,
             length: int) -> np.ndarray:
    """Pine ``ta.atr(length)`` = ``ta.rma(ta.tr(true), length)``.

    * True range on the first bar is ``high - low`` (previous close is na).
    * RMA is seeded with the SMA of the first ``length`` true ranges, so the
      first valid value sits at index ``length - 1``; earlier bars are NaN.
    * Afterwards ``rma = alpha * tr + (1 - alpha) * rma[1]``, alpha = 1/length.
    """
    n = len(close)
    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    if n > 1:
        prev_close = close[:-1]
        tr[1:] = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - prev_close), np.abs(low[1:] - prev_close)),
        )

    atr = np.full(n, np.nan, dtype=np.float64)
    if n >= length:
        alpha = 1.0 / length
        atr[length - 1] = tr[:length].mean()
        for i in range(length, n):
            atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i - 1]
    return atr


def compute_supertrend(high, low, close, atr_period: int = DEFAULT_ATR_PERIOD,
                       factor: float = DEFAULT_FACTOR
                       ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(supertrend, direction, atr)`` as numpy arrays.

    ``supertrend`` here is the *raw* Pine series (0.0 on the first bar and NaN
    while ATR warms up); ``supertrend()`` below masks those bars. ``direction``
    is -1 (uptrend) or 1 (downtrend).
    """
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    n = len(close)
    if not (len(high) == len(low) == n):
        raise ValueError("high, low and close must have the same length")

    atr = _atr_rma(high, low, close, atr_period)

    hl2 = ((high + low) / 2.0).tolist()
    close_l = close.tolist()
    atr_l = atr.tolist()

    st_out = [math.nan] * n
    dir_out = [1] * n

    prev_lower = 0.0          # nz(lowerBand[1])
    prev_upper = 0.0          # nz(upperBand[1])
    prev_st = math.nan        # superTrend[1]

    for i in range(n):
        a = atr_l[i]
        upper = hl2[i] + factor * a      # NaN while ATR is NaN (as in Pine)
        lower = hl2[i] - factor * a
        prev_close = close_l[i - 1] if i > 0 else math.nan

        # NaN comparisons are False in Python, matching Pine's na semantics.
        if not (lower > prev_lower or prev_close < prev_lower):
            lower = prev_lower
        if not (upper < prev_upper or prev_close > prev_upper):
            upper = prev_upper

        if i == 0 or math.isnan(atr_l[i - 1]):
            direction = 1
        elif prev_st == prev_upper:
            direction = -1 if close_l[i] > upper else 1
        else:
            direction = 1 if close_l[i] < lower else -1

        st = lower if direction == -1 else upper

        st_out[i] = st
        dir_out[i] = direction
        # prevLowerBand / prevUpperBand = nz(band[1]): NaN (warm-up) becomes 0.0
        prev_lower = 0.0 if math.isnan(lower) else lower
        prev_upper = 0.0 if math.isnan(upper) else upper
        prev_st = st

    return (np.asarray(st_out, dtype=np.float64),
            np.asarray(dir_out, dtype=np.int8), atr)


def _normalise_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case columns, check required ones, sort, drop dup index / NaN rows."""
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")
    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]
    missing = [c for c in ("open", "high", "low", "close") if c not in out.columns]
    if missing:
        raise ValueError(f"DataFrame is missing required column(s): {missing}")
    for c in ("open", "high", "low", "close"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=["open", "high", "low", "close"])
    if out.index.has_duplicates:
        out = out[~out.index.duplicated(keep="last")]
    out = out.sort_index()
    if out.empty:
        raise ValueError("No valid OHLC rows to process")
    return out


def supertrend(df: pd.DataFrame, atr_period: int = DEFAULT_ATR_PERIOD,
               factor: float = DEFAULT_FACTOR) -> pd.DataFrame:
    """Compute Supertrend for an OHLC DataFrame; returns the frame with new columns."""
    if int(atr_period) != atr_period or atr_period < 1:
        raise ValueError("atr_period must be an integer >= 1")
    if not (factor >= 0.01):
        raise ValueError("factor must be >= 0.01")
    atr_period = int(atr_period)

    out = _normalise_ohlc(df)
    n = len(out)

    st_raw, direction, atr = compute_supertrend(
        out["high"].to_numpy(), out["low"].to_numpy(), out["close"].to_numpy(),
        atr_period, float(factor))

    # Pine: supertrend := barstate.isfirst ? na : supertrend. Bars where ATR is
    # still undefined only hold Pine's 0.0 placeholder, so they are masked too.
    warmup = np.isnan(atr)
    warmup[0] = True
    st = np.where(warmup, np.nan, st_raw)

    up = direction < 0
    out["atr"] = atr
    out["supertrend"] = st
    out["direction"] = direction
    out["trend"] = np.where(warmup, "", np.where(up, "UP", "DOWN"))
    out["up_trend"] = np.where(up, st, np.nan)
    out["down_trend"] = np.where(~up, st, np.nan)

    body_middle = np.array((out["open"] + out["close"]) / 2.0, dtype=np.float64)
    body_middle[0] = np.nan
    out["body_middle"] = body_middle

    prev_dir = np.concatenate(([np.nan], direction[:-1].astype(np.float64)))
    cur_dir = direction.astype(np.float64)
    valid = ~np.isnan(prev_dir)                  # direction[1] is na on bar 0
    out["down_to_up"] = valid & (prev_dir > cur_dir)
    out["up_to_down"] = valid & (prev_dir < cur_dir)
    out["trend_change"] = valid & (prev_dir != cur_dir)
    out["signal"] = np.where(out["down_to_up"], "BUY",
                             np.where(out["up_to_down"], "SELL", ""))
    assert len(out) == n
    return out


# --------------------------------------------------------------------------- #
# Data loading (optional convenience; the core above is data-source agnostic)
# --------------------------------------------------------------------------- #
def _resolve_timeframe(timeframe: str) -> Tuple[str, Optional[str]]:
    """Return (yfinance interval, pandas resample rule or None)."""
    tf = str(timeframe).strip().lower()
    if tf in _NATIVE_INTERVALS:
        return _NATIVE_INTERVALS[tf], None
    m = re.fullmatch(r"(\d+)h", tf)
    if m and int(m.group(1)) >= 2:
        return "60m", f"{int(m.group(1))}h"
    raise ValueError(
        f"Unsupported timeframe '{timeframe}'. Use one of "
        f"{sorted(set(_NATIVE_INTERVALS))} or a multi-hour value such as 2h, 4h.")


def _normalise_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    if not s:
        raise ValueError("symbol is empty")
    if s.startswith("NSE:"):
        s = s[4:]
    if "." in s or s.startswith("^") or "=" in s:
        return s
    return f"{s}.NS"


def resample_ohlc(df: pd.DataFrame, rule: str,
                  offset: str = NSE_SESSION_OFFSET) -> pd.DataFrame:
    """Aggregate 1h bars to a multi-hour timeframe anchored on the session open."""
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in df.columns:
        agg["volume"] = "sum"
    res = df.resample(rule, offset=offset).agg(agg)
    return res.dropna(subset=["open", "high", "low", "close"])


def fetch_ohlc(symbol: str, timeframe: str = DEFAULT_TIMEFRAME,
               period: Optional[str] = None) -> pd.DataFrame:
    """Download OHLC data with yfinance. NSE symbols get '.NS' appended."""
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise ImportError("yfinance is required: pip install yfinance") from exc

    interval, rule = _resolve_timeframe(timeframe)
    if period is None:
        period = _DEFAULT_PERIOD.get(interval, "5y")

    raw = yf.Ticker(_normalise_symbol(symbol)).history(
        period=period, interval=interval, auto_adjust=False)
    if raw is None or raw.empty:
        raise RuntimeError(f"No data returned for {symbol} ({timeframe}, {period})")

    raw.columns = [str(c).strip().lower() for c in raw.columns]
    keep = [c for c in ("open", "high", "low", "close", "volume") if c in raw.columns]
    df = raw[keep].dropna(subset=["open", "high", "low", "close"])
    if rule is not None:
        df = resample_ohlc(df, rule)
    return df


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Supertrend (Pine v6 port)")
    p.add_argument("symbol", nargs="?", help="NSE symbol, e.g. KOPRAN (omit when using --csv)")
    p.add_argument("--timeframe", default=DEFAULT_TIMEFRAME,
                   help="e.g. 15m, 1h, 2h, 4h, 1d, 1wk (default: 1d). Ignored with --csv")
    p.add_argument("--atr-period", type=int, default=DEFAULT_ATR_PERIOD, help="ATR length (default 10)")
    p.add_argument("--factor", type=float, default=DEFAULT_FACTOR, help="Factor (default 3.0)")
    p.add_argument("--period", default=None, help="yfinance look-back, e.g. 700d, 5y")
    p.add_argument("--csv", default=None, help="Read OHLC from a CSV (first column = datetime)")
    p.add_argument("--rows", type=int, default=30, help="Rows to print (0 = all)")
    p.add_argument("--save-csv", default=None, help="Write the full result to this CSV path")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        if args.csv:
            df = pd.read_csv(args.csv, index_col=0, parse_dates=True)
        elif args.symbol:
            df = fetch_ohlc(args.symbol, args.timeframe, args.period)
        else:
            print("error: provide a symbol or --csv", file=sys.stderr)
            return 2
        result = supertrend(df, args.atr_period, args.factor)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.save_csv:
        result.to_csv(args.save_csv)

    view = result[["close", "supertrend", "direction", "trend", "signal"]].copy()
    view[["close", "supertrend"]] = view[["close", "supertrend"]].round(2)
    view.index.name = "date"
    if args.rows > 0:
        view = view.tail(args.rows)
    print(view.to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
