#!/usr/bin/env python3
"""
relative_strength.py
====================

Python 3 port of the TradingView Pine Script v6 indicator
"Relative Strength" (c) bharatTrader, Mozilla Public License 2.0.

    RS = (base / base[length]) / (comparative / comparative[length]) - 1

Every Pine output is reproduced bar by bar:

    Pine                                   ->  column in the result DataFrame
    -------------------------------------------------------------------------
    res                                    ->  rs
    resColor                               ->  rs_color
    plot(showZeroLine ? 0 : na)            ->  zero_line
    zeroLineColor                          ->  zero_line_color
    angle0  (radians)                      ->  rs_trend_angle
    sma_res                                ->  rs_ma
    plot(showMA ? sma_res : na)            ->  rs_ma_plot
    ma_color                               ->  ma_color
    sma_symb                               ->  price_sma
    pos_div / neg_div / div_started        ->  pos_div / neg_div / div_started
    plot(showBubbles and div_started ...)  ->  bubble
    div_color                              ->  bubble_color ('bullish'/'bearish')
    alertcondition(ma_rising)              ->  alert_rising_strength
    alertcondition(ma_falling)             ->  alert_declining_strength
    (added) RS line vs zero                ->  rs_position ('ABOVE_0'/'BELOW_0'/'AT_0')
    (added) ta.rsi(close, 14)              ->  rsi_14
    (added) long RS (period 52) vs zero    ->  rs_long, long_rs_position
    (added) RSI >= 60 -> BUY, else SELL    ->  rsi_signal
    refDateLabel (last bar only)           ->  reference_label() helper

Usage (CLI, data from Yahoo Finance via yfinance):

    python relative_strength.py NSE:RELIANCE
    python relative_strength.py TATAMOTORS --timeframe 1d --history 30
    python relative_strength.py TATAMOTORS --timeframe 1w --history 30 --copy
    python relative_strength.py NSE:SSWL --timeframe 4h --show-ma --rs-trend --csv sswl_rs.csv

Usage (library, with your own OHLC data, e.g. from a database):

    from relative_strength import RSSettings, compute_relative_strength
    result = compute_relative_strength(stock_df, nifty_df, RSSettings(length=123))

Requirements: pandas, numpy  (+ yfinance only for the CLI / fetch_ohlcv)
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

import numpy as np
import pandas as pd

IST = "Asia/Kolkata"
NSE_SESSION_START = "09:15"

GREEN, RED, BLUE, MAROON, GRAY = "green", "red", "blue", "maroon", "gray"

# --------------------------------------------------------------------------- #
# Inputs (mirror the Pine inputs; plot-only colour inputs are labels here)
# --------------------------------------------------------------------------- #
SOURCE_FUNCS: Dict[str, Callable[[pd.DataFrame], pd.Series]] = {
    "open": lambda d: d["open"],
    "high": lambda d: d["high"],
    "low": lambda d: d["low"],
    "close": lambda d: d["close"],
    "hl2": lambda d: (d["high"] + d["low"]) / 2.0,
    "hlc3": lambda d: (d["high"] + d["low"] + d["close"]) / 3.0,
    "ohlc4": lambda d: (d["open"] + d["high"] + d["low"] + d["close"]) / 4.0,
    "hlcc4": lambda d: (d["high"] + d["low"] + 2.0 * d["close"]) / 4.0,
}

SOURCE_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "open": ("open",),
    "high": ("high",),
    "low": ("low",),
    "close": ("close",),
    "hl2": ("high", "low"),
    "hlc3": ("high", "low", "close"),
    "ohlc4": ("open", "high", "low", "close"),
    "hlcc4": ("high", "low", "close"),
}


@dataclass(frozen=True)
class RSSettings:
    source: str = "close"                   # Source
    comparative_symbol: str = "NSE:NIFTY"   # Comparative Symbol
    length: int = 16                        # Period (Pine default is 123)
    show_zero_line: bool = True             # Show Zero Line
    show_ref_date_label: bool = True        # Show Reference Label
    toggle_rs_color: bool = True            # Toggle RS color on crossovers
    show_rs_trend: bool = False             # RS Trend
    trend_range: int = 5                    # Range ('base' in Pine)
    show_ma: bool = False                   # RS Mean (show)
    length_rs_ma: int = 50                  # RS Mean period
    show_ma_color: bool = True              # RS Mean trend colour
    show_bubbles: bool = True               # Price Confirmation (show)
    length_price_sma: int = 50              # Price Confirmation period
    rsi_length: int = 14                    # (added) RSI length, on base close
    long_length: int = 52                   # (added) Long RS period (same formula as `length`)
    rsi_buy_level: float = 60.0             # (added) RSI >= this -> BUY, otherwise SELL

    def validate(self) -> None:
        if self.source not in SOURCE_FUNCS:
            raise ValueError(
                f"source must be one of {sorted(SOURCE_FUNCS)}, got {self.source!r}"
            )
        for name in ("length", "trend_range", "length_rs_ma", "length_price_sma", "rsi_length", "long_length"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
        if isinstance(self.rsi_buy_level, bool) or not isinstance(self.rsi_buy_level, (int, float)):
            raise ValueError(f"rsi_buy_level must be a number, got {self.rsi_buy_level!r}")


# --------------------------------------------------------------------------- #
# Pine built-in equivalents
# --------------------------------------------------------------------------- #
def ta_sma(series: pd.Series, length: int) -> pd.Series:
    """ta.sma: na until `length` valid values; any na inside the window -> na."""
    return series.rolling(window=length, min_periods=length).mean()


def ta_rising(series: pd.Series, length: int) -> pd.Series:
    """ta.rising: current value greater than each of the previous `length` values."""
    prev_max = series.shift(1).rolling(window=length, min_periods=length).max()
    return (series > prev_max).astype(bool)


def ta_falling(series: pd.Series, length: int) -> pd.Series:
    """ta.falling: current value less than each of the previous `length` values."""
    prev_min = series.shift(1).rolling(window=length, min_periods=length).min()
    return (series < prev_min).astype(bool)


def ta_rma(series: pd.Series, length: int) -> pd.Series:
    """ta.rma: seeded with ta.sma(length) when the previous value is na, then
    alpha * src + (1 - alpha) * prev with alpha = 1 / length."""
    x = series.to_numpy(dtype=float)
    out = np.full(len(x), np.nan)
    alpha = 1.0 / length
    prev = np.nan
    for i in range(len(x)):
        if np.isnan(prev):
            if i >= length - 1:
                window = x[i - length + 1:i + 1]
                if not np.isnan(window).any():
                    prev = window.mean()
        else:
            prev = alpha * x[i] + (1.0 - alpha) * prev
        out[i] = prev
    return pd.Series(out, index=series.index)


def ta_rsi(series: pd.Series, length: int) -> pd.Series:
    """ta.rsi: Wilder RSI built on ta.rma, same edge rules as Pine."""
    change = series.diff()
    up = ta_rma(change.clip(lower=0.0), length)
    down = ta_rma((-change).clip(lower=0.0), length)
    rsi = 100.0 - 100.0 / (1.0 + up / down)
    rsi = rsi.where(up != 0.0, 0.0)
    rsi = rsi.where(down != 0.0, 100.0)
    return rsi.where(up.notna() & down.notna())


# --------------------------------------------------------------------------- #
# Data preparation
# --------------------------------------------------------------------------- #
def _prepare_ohlc(df: pd.DataFrame, name: str, needed: Tuple[str, ...]) -> pd.DataFrame:
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise ValueError(f"{name} data is empty or not a DataFrame")

    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]

    if not isinstance(out.index, pd.DatetimeIndex):
        for cand in ("datetime", "date", "time", "timestamp"):
            if cand in out.columns:
                out[cand] = pd.to_datetime(out[cand])
                out = out.set_index(cand)
                break
        else:
            raise ValueError(
                f"{name} data needs a DatetimeIndex or a datetime/date/time/timestamp column"
            )

    missing = [c for c in needed if c not in out.columns]
    if missing:
        raise ValueError(f"{name} data is missing column(s): {missing}")

    for col in needed:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.sort_index(kind="mergesort")
    out = out[~out.index.duplicated(keep="last")]
    if out.index.tz is not None:
        out.index = out.index.tz_convert(IST)
    return out


def _harmonize_tz(base: pd.DataFrame, comp: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Make both indexes tz-aware (IST) or both naive so they can be aligned."""
    base_aware = base.index.tz is not None
    comp_aware = comp.index.tz is not None
    if base_aware and not comp_aware:
        comp = comp.copy()
        comp.index = comp.index.tz_localize(IST)
    elif comp_aware and not base_aware:
        base = base.copy()
        base.index = base.index.tz_localize(IST)
    return base, comp


# --------------------------------------------------------------------------- #
# Core calculation
# --------------------------------------------------------------------------- #
def compute_relative_strength(
    base_df: pd.DataFrame,
    comparative_df: pd.DataFrame,
    settings: Optional[RSSettings] = None,
) -> pd.DataFrame:
    """
    Compute the indicator on the bars of `base_df`.

    Both DataFrames must be the same timeframe (Pine requests both symbols on
    timeframe.period). The comparative series is aligned to the base bars like
    request.security with gaps off: a missing comparative bar takes the most
    recent earlier value.
    """
    s = settings or RSSettings()
    s.validate()

    needed = SOURCE_COLUMNS[s.source]
    base_needed = needed if "close" in needed else needed + ("close",)  # RSI uses close
    base = _prepare_ohlc(base_df, "base", base_needed)
    comp = _prepare_ohlc(comparative_df, "comparative", needed)
    base, comp = _harmonize_tz(base, comp)

    src = SOURCE_FUNCS[s.source]
    base_symbol = src(base).astype(float)
    comp_symbol = src(comp).astype(float).reindex(base_symbol.index, method="ffill")

    # res = baseSymbol / baseSymbol[length] / (comparativeSymbol / comparativeSymbol[length]) - 1
    L = s.length
    res = (base_symbol / base_symbol.shift(L)) / (comp_symbol / comp_symbol.shift(L)) - 1.0
    res = res.replace([np.inf, -np.inf], np.nan)

    # resColor = toggleRSColor ? res > 0 ? green : red : blue
    if s.toggle_rs_color:
        rs_color = np.where(res > 0, GREEN, RED)
    else:
        rs_color = np.full(len(res), BLUE, dtype=object)

    # y0 = res - res[base] ; angle0 = atan(y0 / base)
    B = s.trend_range
    y0 = res - res.shift(B)
    angle0 = np.arctan(y0 / B)

    # zeroLineColor = showRSTrend ? angle0 > 0 ? green : maroon : maroon
    if s.show_rs_trend:
        zero_line_color = np.where(angle0 > 0.0, GREEN, MAROON)
    else:
        zero_line_color = np.full(len(res), MAROON, dtype=object)

    sma_res = ta_sma(res, s.length_rs_ma)
    sma_symb = ta_sma(base_symbol, s.length_price_sma)

    pos_div = ta_rising(sma_symb, 3) & (base_symbol >= sma_symb)
    neg_div = ta_falling(sma_symb, 3) & (base_symbol < sma_symb)
    div_started = pos_div | neg_div
    bubble_color = np.where(pos_div, "bullish", np.where(neg_div, "bearish", None))

    ma_rising = ta_rising(sma_res, 3)
    ma_falling = ta_falling(sma_res, 3)
    if s.show_ma_color:
        ma_color = np.where(ma_rising, GREEN, np.where(ma_falling, RED, GRAY))
    else:
        ma_color = np.full(len(res), GRAY, dtype=object)

    # (added) Long RS: identical formula to `res`, with the long period (default 52)
    LL = s.long_length
    res_long = (base_symbol / base_symbol.shift(LL)) / (comp_symbol / comp_symbol.shift(LL)) - 1.0
    res_long = res_long.replace([np.inf, -np.inf], np.nan)

    # (added) RSI signal: BUY when RSI >= rsi_buy_level, SELL when below, None while RSI is na
    rsi_series = ta_rsi(base["close"].astype(float), s.rsi_length)
    rsi_signal = np.where(
        rsi_series.isna(), None,
        np.where(rsi_series >= s.rsi_buy_level, "BUY", "SELL"),
    )

    nan_series = pd.Series(np.nan, index=res.index)
    result = pd.DataFrame(
        {
            "close": base["close"],
            "source": base_symbol,
            "comparative_source": comp_symbol,
            "rs": res,
            "rs_color": rs_color,
            "zero_line": 0.0 if s.show_zero_line else np.nan,
            "zero_line_color": zero_line_color,
            "rs_trend_angle": angle0,
            "rs_ma": sma_res,
            "rs_ma_plot": sma_res if s.show_ma else nan_series,
            "ma_color": ma_color,
            "price_sma": sma_symb,
            "pos_div": pos_div,
            "neg_div": neg_div,
            "div_started": div_started,
            "bubble": res.where(div_started) if s.show_bubbles else nan_series,
            "bubble_color": bubble_color,
            "alert_rising_strength": ma_rising,
            "alert_declining_strength": ma_falling,
            "rs_position": np.where(res > 0, "ABOVE_0",
                                    np.where(res < 0, "BELOW_0",
                                             np.where(res == 0, "AT_0", None))),
            f"rsi_{s.rsi_length}": ta_rsi(base["close"].astype(float), s.rsi_length),
            "rs_long": res_long,
            "long_rs_position": np.where(res_long > 0, "ABOVE_0",
                                         np.where(res_long < 0, "BELOW_0",
                                                  np.where(res_long == 0, "AT_0", None))),
            "rsi_signal": rsi_signal,
        },
        index=base_symbol.index,
    )
    return result


def reference_label(result: pd.DataFrame, settings: Optional[RSSettings] = None) -> Optional[dict]:
    """
    The label Pine draws on the last bar at bar_index - length.
    Returns None when disabled or when there are not enough bars (time[length] is na).
    """
    s = settings or RSSettings()
    if not s.show_ref_date_label:
        return None
    n, L = len(result), s.length
    if n <= L:
        return None
    pos = n - 1 - L
    ref_time = result.index[pos]
    rs_at_ref = result["rs"].iloc[pos]  # res[length] on the last bar
    return {
        "time": ref_time,
        "text": f"RS-{L} reference, {ref_time.day}-{ref_time.month}-{ref_time.year}",
        "style": "label_up" if rs_at_ref > 0 else "label_down",
    }


# --------------------------------------------------------------------------- #
# Data fetching (yfinance) and timeframe handling
# --------------------------------------------------------------------------- #
# timeframe -> (yfinance interval, default history period)
NATIVE_TIMEFRAMES: Dict[str, Tuple[str, str]] = {
    "1m": ("1m", "7d"),
    "5m": ("5m", "59d"),
    "15m": ("15m", "59d"),
    "30m": ("30m", "59d"),
    "1h": ("1h", "720d"),
    "1d": ("1d", "10y"),
    "1wk": ("1wk", "max"),
    "1mo": ("1mo", "max"),
}
# timeframe -> minutes, built from 1h bars anchored at the NSE open (as TradingView does)
RESAMPLED_TIMEFRAMES: Dict[str, int] = {"2h": 120, "3h": 180, "4h": 240}

TIMEFRAME_ALIASES = {
    "1": "1m", "5": "5m", "15": "15m", "30": "30m",
    "60": "1h", "60m": "1h", "1hr": "1h",
    "120": "2h", "180": "3h", "240": "4h", "4hr": "4h",
    "d": "1d", "1day": "1d", "w": "1wk", "1w": "1wk", "m": "1mo", "1mth": "1mo",
}

YAHOO_INDEX_MAP = {
    "NIFTY": "^NSEI",
    "NIFTY50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
}


def normalize_timeframe(timeframe: str) -> str:
    tf = str(timeframe).strip()
    key = tf.lower()
    if key == "1m" and tf in ("1M",):  # TradingView '1M' = 1 month
        return "1mo"
    key = TIMEFRAME_ALIASES.get(key, key)
    if key in NATIVE_TIMEFRAMES or key in RESAMPLED_TIMEFRAMES:
        return key
    supported = sorted(set(NATIVE_TIMEFRAMES) | set(RESAMPLED_TIMEFRAMES))
    raise ValueError(f"Unsupported timeframe {timeframe!r}. Supported: {supported}")


def tv_to_yahoo(symbol: str) -> str:
    """'NSE:RELIANCE' -> 'RELIANCE.NS', 'NSE:NIFTY' -> '^NSEI', 'BSE:X' -> 'X.BO'."""
    sym = symbol.strip()
    if sym.startswith("^") or "." in sym:
        return sym
    exchange, _, ticker = sym.upper().rpartition(":")
    exchange = exchange or "NSE"
    if ticker in YAHOO_INDEX_MAP:
        return YAHOO_INDEX_MAP[ticker]
    if exchange == "NSE":
        return f"{ticker}.NS"
    if exchange == "BSE":
        return f"{ticker}.BO"
    raise ValueError(f"Cannot map {symbol!r} to a Yahoo Finance ticker; pass it directly")


def resample_intraday(df: pd.DataFrame, minutes: int, session_start: str = NSE_SESSION_START) -> pd.DataFrame:
    """Aggregate intraday bars into `minutes` bars anchored at the daily session open."""
    if df.empty:
        return df
    hh, mm = (int(x) for x in session_start.split(":"))
    idx = df.index
    start = idx.normalize() + pd.Timedelta(hours=hh, minutes=mm)
    offset = np.asarray((idx - start).total_seconds() // 60, dtype=np.int64)
    keep = offset >= 0
    df, start, offset = df.loc[keep], start[keep], offset[keep]
    bar_start = start + pd.to_timedelta((offset // minutes) * minutes, unit="min")

    spec = {
        "open": ("open", "first"),
        "high": ("high", "max"),
        "low": ("low", "min"),
        "close": ("close", "last"),
    }
    if "volume" in df.columns:
        spec["volume"] = ("volume", "sum")
    out = df.groupby(bar_start).agg(**spec)
    out.index.name = "datetime"
    return out.dropna(subset=["close"])


def fetch_ohlcv(symbol: str, timeframe: str = "4h", period: Optional[str] = None) -> pd.DataFrame:
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise ImportError("yfinance is required for fetching: pip install yfinance") from exc

    tf = normalize_timeframe(timeframe)
    if tf in RESAMPLED_TIMEFRAMES:
        interval, default_period = NATIVE_TIMEFRAMES["1h"]
    else:
        interval, default_period = NATIVE_TIMEFRAMES[tf]

    yahoo = tv_to_yahoo(symbol)
    raw = yf.Ticker(yahoo).history(
        period=period or default_period, interval=interval, auto_adjust=False, actions=False
    )
    if raw is None or raw.empty:
        raise ValueError(f"No data returned for {symbol} ({yahoo}) on {tf}")

    df = raw.rename(columns=lambda c: str(c).strip().lower())
    cols = [c for c in ("open", "high", "low", "close", "volume") if c in df.columns]
    df = df[cols].dropna(subset=["close"])
    if df.index.tz is not None:
        df.index = df.index.tz_convert(IST)
    df = df.sort_index(kind="mergesort")
    df = df[~df.index.duplicated(keep="last")]

    if tf in RESAMPLED_TIMEFRAMES:
        df = resample_intraday(df, RESAMPLED_TIMEFRAMES[tf])
    return df


def run_for_symbol(
    symbol: str,
    timeframe: str = "1d",
    settings: Optional[RSSettings] = None,
    period: Optional[str] = None,
) -> pd.DataFrame:
    s = settings or RSSettings()
    base_df = fetch_ohlcv(symbol, timeframe, period)
    comp_df = fetch_ohlcv(s.comparative_symbol, timeframe, period)
    result = compute_relative_strength(base_df, comp_df, s)
    close = base_df["close"].astype(float)
    ema_9 = close.ewm(span=9, adjust=False).mean()
    ema_20 = close.ewm(span=20, adjust=False).mean()
    result["9ema_dist"] = (close / ema_9 - 1.0) * 100.0
    result["20ema_dist"] = (close / ema_20 - 1.0) * 100.0

    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Relative Strength (bharatTrader) - Python port")
    p.add_argument("symbol", help="Stock, e.g. NSE:RELIANCE or RELIANCE")
    p.add_argument("--timeframe", "-t", default="4h", help="1m 5m 15m 30m 1h 2h 3h 4h 1d 1wk 1mo (default 4h)")
    p.add_argument("--period", default=None, help="yfinance history period override, e.g. 2y, 720d")
    p.add_argument("--comparative", default="NSE:NIFTY", help="Comparative symbol (default NSE:NIFTY)")
    p.add_argument("--source", default="close", choices=sorted(SOURCE_FUNCS))
    p.add_argument("--length", type=int, default=16, help="RS period (default 16; Pine default 123)")
    p.add_argument("--no-zero-line", dest="show_zero_line", action="store_false")
    p.add_argument("--no-ref-label", dest="show_ref_date_label", action="store_false")
    p.add_argument("--no-rs-color", dest="toggle_rs_color", action="store_false")
    p.add_argument("--rs-trend", dest="show_rs_trend", action="store_true")
    p.add_argument("--trend-range", type=int, default=5)
    p.add_argument("--show-ma", dest="show_ma", action="store_true")
    p.add_argument("--ma-length", type=int, default=50)
    p.add_argument("--no-ma-color", dest="show_ma_color", action="store_false")
    p.add_argument("--no-bubbles", dest="show_bubbles", action="store_false")
    p.add_argument("--price-sma-length", type=int, default=50)
    p.add_argument("--rsi-length", type=int, default=14, help="RSI length (default 14)")
    p.add_argument("--long-length", type=int, default=52, help="Long RS period (default 52)")
    p.add_argument("--rsi-buy-level", type=float, default=60.0, help="RSI >= this -> BUY, else SELL (default 60)")
    p.add_argument("--history", type=int, default=20, help="Number of most recent bars to print")
    p.add_argument("--csv", default=None, help="Save the full result to this CSV path")
    p.add_argument("--copy", action="store_true", help="Copy the output table to the Windows clipboard")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = RSSettings(
        source=args.source,
        comparative_symbol=args.comparative,
        length=args.length,
        show_zero_line=args.show_zero_line,
        show_ref_date_label=args.show_ref_date_label,
        toggle_rs_color=args.toggle_rs_color,
        show_rs_trend=args.show_rs_trend,
        trend_range=args.trend_range,
        show_ma=args.show_ma,
        length_rs_ma=args.ma_length,
        show_ma_color=args.show_ma_color,
        show_bubbles=args.show_bubbles,
        length_price_sma=args.price_sma_length,
        rsi_length=args.rsi_length,
        long_length=args.long_length,
        rsi_buy_level=args.rsi_buy_level,
    )
    try:
        settings.validate()
        if args.history < 1:
            raise ValueError("--history must be >= 1")
        result = run_for_symbol(args.symbol, args.timeframe, settings, args.period)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    rsi_col = f"rsi_{settings.rsi_length}"
    table = result[
        ["close", "9ema_dist", "20ema_dist", rsi_col, "rs_position", "long_rs_position", "rsi_signal"]
    ].tail(args.history).copy()
    table = table.rename(columns={"rs_position": "short_rs_position"})
    table.insert(0, "date", table.index.strftime("%Y-%m-%d"))
    table[rsi_col] = table[rsi_col].round(2)
    table["close"] = table["close"].round(2)
    table["9ema_dist"] = table["9ema_dist"].round(2)
    table["20ema_dist"] = table["20ema_dist"].round(2)
    output = table.to_csv(sep="\t", index=False)
    if args.copy:
        try:
            subprocess.run(["clip.exe"], input=output, text=True, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Error copying output to clipboard: {exc}", file=sys.stderr)
            return 1
    print(output, end="")

    if args.csv:
        result.to_csv(args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
