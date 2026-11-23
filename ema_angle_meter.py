#!/usr/bin/env python3
"""
ema_angle_meter.py
==================
Python port of the TradingView Pine v6 indicator "EMA 20 Angle Meter".

Pine logic reproduced exactly
-----------------------------
    ema20  = ta.ema(close, emaLength)            -> seeded with first close (no SMA seed)
    atr    = ta.atr(atrLength)                   -> Wilder RMA of True Range, SMA-seeded
    slope  = (ema20 - ema20[lookback]) / (atr * lookback)      (0 if atr == 0)
    angle  = atan(slope) * 180 / pi
    trend  = BULLISH if angle >  flatThreshold
             BEARISH if angle < -flatThreshold
             FLAT    otherwise

Deliberate difference: Pine silently treats the ATR warm-up bars (first
atr_length - 1 bars) as slope = 0 / "FLAT". Here those bars are NaN / "N/A"
so a not-yet-valid reading is never mistaken for a genuine flat reading.

Usage (CLI)
-----------
    python ema_angle_meter.py RELIANCE                    # last 120 daily bars
    python ema_angle_meter.py RELIANCE --bars 250 --plot
    python ema_angle_meter.py SOBHA --interval 4h --bars 80   # 4-hour chart
    python ema_angle_meter.py TCS --interval 1wk --bars 100 --csv tcs_angle.csv
    python ema_angle_meter.py RELIANCE --ema-length 20 --lookback 5 \
                              --atr-length 14 --flat-threshold 5

Usage (import into your project)
--------------------------------
    from ema_angle_meter import (
        EmaAngleConfig, compute_ema_angle, get_angle_history, latest_reading,
    )

    # 1) Stock passed as a parameter -> fetches NSE data and returns history
    hist = get_angle_history("RELIANCE", bars=120)
    print(latest_reading(hist))

    # 2) You already have an OHLC DataFrame (e.g. from your DB / Kite)
    out = compute_ema_angle(df)          # df needs columns: high, low, close
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np
import pandas as pd

__all__ = [
    "EmaAngleConfig",
    "compute_ema_angle",
    "fetch_ohlc",
    "get_angle_history",
    "latest_reading",
    "plot_angle_history",
    "resample_nse_4h",
]

# Colours matching the Pine script (lime / red / yellow)
COLOR_BULL = "#00E676"
COLOR_BEAR = "#FF5252"
COLOR_FLAT = "#FFEB3B"

TREND_BULL = "BULLISH"
TREND_BEAR = "BEARISH"
TREND_FLAT = "FLAT"
TREND_NA = "N/A"


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EmaAngleConfig:
    """Indicator inputs (defaults identical to the Pine script)."""

    ema_length: int = 20          # input.int  "EMA Length"
    lookback: int = 5             # input.int  "Slope Lookback Bars" (minval=1)
    atr_length: int = 14          # input.int  "ATR Normalization Length"
    flat_threshold: float = 6.0   # input.float "Flat Threshold (Degrees)"

    def __post_init__(self) -> None:
        if self.ema_length < 1:
            raise ValueError("ema_length must be >= 1")
        if self.lookback < 1:
            raise ValueError("lookback must be >= 1 (Pine minval=1)")
        if self.atr_length < 1:
            raise ValueError("atr_length must be >= 1")
        if self.flat_threshold < 0:
            raise ValueError("flat_threshold must be >= 0")


# --------------------------------------------------------------------------- #
# Core indicator maths
# --------------------------------------------------------------------------- #
def _normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with lower-case high/low/close float columns."""
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):  # yfinance multi-level columns
        out.columns = out.columns.get_level_values(0)
    out.columns = [str(c).strip().lower() for c in out.columns]

    missing = [c for c in ("high", "low", "close") if c not in out.columns]
    if missing:
        raise ValueError(f"DataFrame is missing required column(s): {missing}")

    for col in ("high", "low", "close"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["high", "low", "close"])
    if isinstance(out.index, pd.DatetimeIndex):
        if out.index.tz is not None:
            out.index = out.index.tz_localize(None)
        out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Pine ta.tr: first bar = high - low, then max of the three ranges."""
    prev_close = close.shift(1)
    ranges = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    )
    tr = ranges.max(axis=1, skipna=True)  # first bar: NaN legs skipped -> high-low
    return tr


def _rma(values: np.ndarray, length: int) -> np.ndarray:
    """Pine ta.rma: Wilder smoothing, seeded with the SMA of the first `length` values."""
    n = len(values)
    out = np.full(n, np.nan, dtype=float)
    if n < length:
        return out
    seed = float(np.mean(values[:length]))
    out[length - 1] = seed
    prev = seed
    alpha = 1.0 / length
    for i in range(length, n):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out


def _rsi(series: pd.Series, length: int = 14) -> pd.Series:
    """Wilder RSI, seeded with the SMA of the first `length` price changes."""
    delta = series.diff().to_numpy(dtype=float)
    gains = np.clip(delta[1:], 0, None)
    losses = np.clip(-delta[1:], 0, None)
    average_gain = _rma(gains, length)
    average_loss = _rma(losses, length)

    denominator = average_gain + average_loss
    values = np.full(len(series), np.nan, dtype=float)
    rsi = np.full(len(delta) - 1, np.nan, dtype=float)
    np.divide(100 * average_gain, denominator, out=rsi, where=denominator != 0)
    rsi[(average_gain == 0) & (average_loss == 0)] = 50.0
    values[1:] = rsi
    return pd.Series(values, index=series.index)


def _ema(series: pd.Series, length: int) -> pd.Series:
    """Pine ta.ema: alpha = 2/(length+1), seeded with the first value."""
    return series.ewm(alpha=2.0 / (length + 1), adjust=False).mean()


def compute_ema_angle(
    df: pd.DataFrame, config: Optional[EmaAngleConfig] = None
) -> pd.DataFrame:
    """
    Compute the EMA angle meter.

    Parameters
    ----------
    df : DataFrame with high / low / close columns (case-insensitive), oldest
         bar first. Feed it as much history as you can (the EMA is seeded
         from the first bar, exactly like Pine, so it needs bars to converge).
    config : EmaAngleConfig (defaults match the Pine script).

    Returns
    -------
    DataFrame (same index) with columns:
        close, ema, ema_distance_pct, atr, rsi_14, slope, angle, trend, color
    """
    cfg = config or EmaAngleConfig()
    data = _normalise_columns(df)
    if data.empty:
        raise ValueError("No valid OHLC rows to process")

    close = data["close"]
    ema = _ema(close, cfg.ema_length)
    ema_distance_pct = (close - ema) / ema.where(ema != 0) * 100
    rsi_14 = _rsi(close)

    tr = _true_range(data["high"], data["low"], close)
    atr = pd.Series(_rma(tr.to_numpy(dtype=float), cfg.atr_length), index=data.index)

    # slope = (ema - ema[lookback]) / (atr * lookback), 0 when atr == 0
    delta = ema - ema.shift(cfg.lookback)
    denom = atr * cfg.lookback
    slope = delta / denom.where(denom != 0)       # atr == 0 -> NaN, fixed below
    slope = slope.where(~((atr == 0) & delta.notna()), 0.0)  # Pine: atr == 0 -> 0

    angle = np.degrees(np.arctan(slope))

    trend = pd.Series(TREND_FLAT, index=data.index, dtype=object)
    trend[angle > cfg.flat_threshold] = TREND_BULL
    trend[angle < -cfg.flat_threshold] = TREND_BEAR
    trend[angle.isna()] = TREND_NA

    color = trend.map(
        {TREND_BULL: COLOR_BULL, TREND_BEAR: COLOR_BEAR, TREND_FLAT: COLOR_FLAT}
    )

    return pd.DataFrame(
        {
            "close": close,
            "ema": ema,
            "ema_distance_pct": ema_distance_pct,
            "atr": atr,
            "rsi_14": rsi_14,
            "slope": slope,
            "angle": angle,
            "trend": trend,
            "color": color,
        },
        index=data.index,
    )


def latest_reading(result: pd.DataFrame) -> Dict[str, object]:
    """Equivalent of Pine's `barstate.islast` table: latest angle + trend."""
    if result.empty:
        raise ValueError("Result is empty")
    last = result.iloc[-1]
    angle = float(last["angle"]) if pd.notna(last["angle"]) else float("nan")
    return {
        "date": result.index[-1],
        "close": float(last["close"]),
        "ema": float(last["ema"]),
        "ema_distance_pct": (
            float(last["ema_distance_pct"])
            if pd.notna(last["ema_distance_pct"])
            else float("nan")
        ),
        "rsi_14": float(last["rsi_14"]) if pd.notna(last["rsi_14"]) else float("nan"),
        "angle": angle,
        "angle_text": "n/a" if math.isnan(angle) else f"{angle:.2f}°",
        "trend": str(last["trend"]),
        "color": str(last["color"]),
    }


# --------------------------------------------------------------------------- #
# Data fetching (NSE via yfinance)
# --------------------------------------------------------------------------- #
# Fetch window per interval. Daily gets 5y so the EMA/ATR have long warm-up.
_PERIOD_BY_INTERVAL = {
    "1m": "7d",
    "2m": "60d",
    "5m": "60d",
    "15m": "60d",
    "30m": "60d",
    "60m": "730d",
    "1h": "730d",
    "4h": "730d",   # built from 1h bars (Yahoo has no native 4h), see resample_nse_4h
    "1d": "5y",
    "1wk": "10y",
    "1mo": "max",
}


def resample_nse_4h(df: pd.DataFrame) -> pd.DataFrame:
    """
    Build TradingView-style NSE 4H bars from 1H bars.

    NSE trades 09:15-15:30, and TradingView's 4H chart for NSE stocks has two
    bars per session: 09:15-13:15 and 13:15-15:30. Yahoo's 1H bars start at
    :15 (09:15, 10:15, ... 15:15), so bars starting before 13:15 go to the
    first bucket and the rest to the second. Each 4H bar is stamped with the
    start time of its first 1H bar.
    """
    data = _normalise_columns(df)
    if not isinstance(data.index, pd.DatetimeIndex):
        raise TypeError("4H resampling needs a DatetimeIndex")

    minutes = data.index.hour * 60 + data.index.minute
    session = np.where(minutes >= 13 * 60 + 15, 1, 0)         # 0 = morning, 1 = afternoon
    day = data.index.normalize()

    agg = {"high": "max", "low": "min", "close": "last"}
    if "open" in data.columns:
        agg["open"] = "first"
    if "volume" in data.columns:
        agg["volume"] = "sum"

    out = data.groupby([day, session]).agg(agg)
    starts = data.index.to_series().groupby([day, session]).min()
    out.index = pd.DatetimeIndex(starts.to_numpy())
    cols = [c for c in ("open", "high", "low", "close", "volume") if c in out.columns]
    return out[cols].sort_index()


def _to_yahoo_symbol(symbol: str, exchange: str = "NS") -> str:
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("symbol must not be empty")
    if sym.startswith("^") or "." in sym:   # index or already suffixed
        return sym
    return f"{sym}.{exchange}"


def fetch_ohlc(symbol: str, interval: str = "1d", exchange: str = "NS") -> pd.DataFrame:
    """
    Download unadjusted OHLC for an NSE symbol (e.g. 'RELIANCE' -> RELIANCE.NS).
    Uses auto_adjust=False so prices match TradingView / Chartink raw prices.
    """
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise ImportError("yfinance is required: pip install yfinance") from exc

    if interval not in _PERIOD_BY_INTERVAL:
        raise ValueError(
            f"Unsupported interval '{interval}'. Choose from {sorted(_PERIOD_BY_INTERVAL)}"
        )

    ticker = _to_yahoo_symbol(symbol, exchange)
    fetch_interval = "1h" if interval == "4h" else interval
    raw = yf.download(
        ticker,
        period=_PERIOD_BY_INTERVAL[interval],
        interval=fetch_interval,
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    if raw is None or raw.empty:
        raise ValueError(f"No data returned for '{ticker}'. Check the symbol / network.")
    data = _normalise_columns(raw)
    if interval == "4h":
        data = resample_nse_4h(data)
    return data


def get_angle_history(
    symbol: str,
    bars: int = 120,
    interval: str = "1d",
    config: Optional[EmaAngleConfig] = None,
    exchange: str = "NS",
) -> pd.DataFrame:
    """
    Fetch `symbol` and return the last `bars` rows of the indicator history.

    Indicators are computed on the FULL downloaded series first and only then
    trimmed, so the values for the displayed bars match TradingView.
    """
    if bars < 1:
        raise ValueError("bars must be >= 1")
    cfg = config or EmaAngleConfig()
    ohlc = fetch_ohlc(symbol, interval=interval, exchange=exchange)
    result = compute_ema_angle(ohlc, cfg)
    return result.tail(bars)


# --------------------------------------------------------------------------- #
# Plotting
# --------------------------------------------------------------------------- #
def plot_angle_history(
    history: pd.DataFrame,
    title: str = "EMA Angle Meter",
    config: Optional[EmaAngleConfig] = None,
    save_path: Optional[str] = None,
    show: bool = True,
):
    """Dark-themed chart: price + colour-coded EMA (top), angle with bands (bottom)."""
    import matplotlib

    if not show:
        matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    cfg = config or EmaAngleConfig()
    if history.empty:
        raise ValueError("history is empty")

    x = np.arange(len(history))
    ema = history["ema"].to_numpy(dtype=float)
    colors = history["color"].fillna(COLOR_FLAT).tolist()

    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [3, 1.4], "hspace": 0.05},
        facecolor="#131722",
    )
    for ax in (ax1, ax2):
        ax.set_facecolor("#131722")
        ax.tick_params(colors="#B2B5BE")
        ax.grid(color="#2A2E39", linewidth=0.6)
        for spine in ax.spines.values():
            spine.set_color("#2A2E39")

    ax1.plot(x, history["close"], color="#787B86", linewidth=1.0, label="Close")
    if len(x) > 1:
        pts = np.column_stack([x, ema]).reshape(-1, 1, 2)
        segs = np.concatenate([pts[:-1], pts[1:]], axis=1)
        # Pine colours each segment by the bar it ends on
        lc = LineCollection(segs, colors=colors[1:], linewidths=2.2)
        ax1.add_collection(lc)
    ax1.set_xlim(-0.5, len(x) - 0.5)
    lo = float(np.nanmin([history["close"].min(), np.nanmin(ema)]))
    hi = float(np.nanmax([history["close"].max(), np.nanmax(ema)]))
    pad = (hi - lo) * 0.05 or 1.0
    ax1.set_ylim(lo - pad, hi + pad)
    ax1.set_title(title, color="white", loc="left", fontsize=13, fontweight="bold")

    reading = latest_reading(history)
    ax1.text(
        0.99, 0.97,
        f"EMA {cfg.ema_length} ANGLE  {reading['angle_text']}\nTREND  {reading['trend']}",
        transform=ax1.transAxes, ha="right", va="top", color=reading["color"],
        fontsize=11, fontweight="bold",
        bbox=dict(facecolor="black", edgecolor="#2A2E39", pad=6),
    )

    ang = history["angle"].to_numpy(dtype=float)
    ax2.bar(x, np.nan_to_num(ang), color=colors, width=0.8)
    ax2.axhline(cfg.flat_threshold, color="#787B86", linestyle="--", linewidth=0.8)
    ax2.axhline(-cfg.flat_threshold, color="#787B86", linestyle="--", linewidth=0.8)
    ax2.axhline(0, color="#B2B5BE", linewidth=0.8)
    ax2.set_ylabel("Angle (°)", color="#B2B5BE")

    # x tick labels from the index
    n_ticks = min(10, len(x))
    tick_pos = np.linspace(0, len(x) - 1, n_ticks).astype(int)
    intraday = isinstance(history.index, pd.DatetimeIndex) and bool(
        (history.index != history.index.normalize()).any()
    )
    fmt = "%d-%b %H:%M" if intraday else "%d-%b-%y"
    labels = [
        history.index[i].strftime(fmt) if isinstance(history.index, pd.DatetimeIndex)
        else str(history.index[i])
        for i in tick_pos
    ]
    ax2.set_xticks(tick_pos)
    ax2.set_xticklabels(labels, rotation=30, ha="right")

    fig.subplots_adjust(left=0.07, right=0.98, top=0.94, bottom=0.12)
    if save_path:
        fig.savefig(save_path, dpi=140, facecolor=fig.get_facecolor())
    if show:
        plt.show()
    return fig


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="EMA Angle Meter (Python port of the TradingView Pine v6 indicator)."
    )
    p.add_argument("symbol", help="NSE symbol, e.g. RELIANCE (suffix .NS added automatically)")
    p.add_argument("--bars", type=int, default=120, help="History bars to show (default 120)")
    p.add_argument(
        "--interval", default="1d", choices=sorted(_PERIOD_BY_INTERVAL),
        help="Bar interval (default 1d)",
    )
    p.add_argument("--ema-length", type=int, default=20)
    p.add_argument("--lookback", type=int, default=5)
    p.add_argument("--atr-length", type=int, default=14)
    p.add_argument("--flat-threshold", type=float, default=5.0)
    p.add_argument("--exchange", default="NS", choices=["NS", "BO"], help="NS=NSE, BO=BSE")
    p.add_argument("--csv", metavar="PATH", help="Save the history to a CSV file")
    p.add_argument("--plot", action="store_true", help="Show a chart")
    p.add_argument("--save-plot", metavar="PATH", help="Save the chart to an image file")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        cfg = EmaAngleConfig(
            ema_length=args.ema_length,
            lookback=args.lookback,
            atr_length=args.atr_length,
            flat_threshold=args.flat_threshold,
        )
        hist = get_angle_history(
            args.symbol, bars=args.bars, interval=args.interval,
            config=cfg, exchange=args.exchange,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    view = hist[
        ["close", "ema", "ema_distance_pct", "atr", "rsi_14", "angle", "trend"]
    ].round(2)
    with pd.option_context("display.max_rows", None, "display.width", 120):
        print(view.to_string())

    r = latest_reading(hist)
    rsi_text = "n/a" if math.isnan(r["rsi_14"]) else f"{r['rsi_14']:.2f}"
    print(
        f"\n{args.symbol.upper()}  |  EMA {cfg.ema_length} ANGLE: {r['angle_text']}"
        f"  |  RSI(14): {rsi_text}  |  TREND: {r['trend']}"
    )

    if args.csv:
        hist.drop(columns=["color"]).to_csv(args.csv, index_label="date")
        print(f"Saved CSV -> {args.csv}")

    if args.plot or args.save_plot:
        plot_angle_history(
            hist,
            title=f"{args.symbol.upper()}  EMA {cfg.ema_length} Angle Meter ({args.interval})",
            config=cfg,
            save_path=args.save_plot,
            show=args.plot,
        )
        if args.save_plot:
            print(f"Saved chart -> {args.save_plot}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
