#!/usr/bin/env python3
"""
trend_regime.py - classify an NSE stock as SIDEWAYS, UPTREND, DOWNTREND or MIXED,
and show day-by-day history so every verdict can be checked against the chart.

Why a different method
----------------------
Indicators such as ADX, EMA slope or efficiency ratio average over a fixed
look-back, so a sharp jump stays "in the window" for weeks and the stock keeps
being called a trend long after it started moving flat. This script instead
asks the question a trader asks when drawing a range:

    "For how many bars has price been contained in a box, and has it been
     oscillating inside it rather than drifting through it?"

Anything before the box (e.g. the jump that preceded it) is irrelevant.

Method - adaptive range-box detection (all on CLOSING prices, ATR-scaled)
------------------------------------------------------------------------
For every bar t, scan windows ending at t (min_bars .. max_bars long) and take
the LONGEST window that satisfies ALL of:

  1. Containment : (highest close - lowest close) <= max_width_atr * ATR(t)
  2. No drift    : |OLS-fitted rise over the window| / box height <= max_drift_ratio
                   (a trend rises through its own range, a range does not)
  3. Oscillation : price swings between the top and bottom quarter of the box
                   at least min_swings times (one-way drift gives at most one)
  4. No breakout : the last `breakout_bars` closes are still inside the box built
                   from the earlier bars (+/- breakout_buffer_atr * ATR)

A bar with such a window is SIDEWAYS. Otherwise the direction is scored from five
signed votes (EMA fast vs slow, close vs EMA slow, +DI vs -DI, net change over
net_window bars, EMA fast slope): score >= direction_min -> UPTREND,
score <= -direction_min -> DOWNTREND, anything weaker -> MIXED (no clear regime).

Causal output and confirmation delay
------------------------------------
Every column uses only data up to that day (no look-ahead), so it is what you
could have known live. A new range needs `min_bars` bars and two swings before it
is recognised, so the first days of a range are confirmed a little later. When a
box is confirmed, `box_start` shows the date the box began, which lets you compare
it with where you would draw the range on a chart.

Usage
-----
    python trend_regime.py SHYAMMETL
    python trend_regime.py KOPRAN SSWL --period 2y
    python trend_regime.py SHYAMMETL --history                      # console, last 365 days
    python trend_regime.py SHYAMMETL --history --output csv         # SHYAMMETL.NS_regime_history.csv
    python trend_regime.py SHYAMMETL --history --output both --days 250 --out-dir out
    

    # as a module (also accepts your own OHLC DataFrame with High/Low/Close)
    from trend_regime import classify, classify_series, build_history, fetch_ohlc
    result = classify(fetch_ohlc("SHYAMMETL"), symbol="SHYAMMETL.NS")

Data: yfinance, NSE `.NS` suffix, daily bars, auto_adjust=False (split-adjusted,
not dividend-adjusted). Not investment advice.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

LOG = logging.getLogger("trend_regime")

REQUIRED_COLUMNS = ("High", "Low", "Close")


# --------------------------------------------------------------------------- #
# Errors, enums, config, result containers
# --------------------------------------------------------------------------- #
class RegimeError(Exception):
    """Base class for all errors raised by this module."""


class DataFetchError(RegimeError):
    """Price data could not be downloaded."""


class InsufficientDataError(RegimeError):
    """Not enough clean bars to compute reliable results."""


class Regime(str, Enum):
    UPTREND = "UPTREND"
    DOWNTREND = "DOWNTREND"
    SIDEWAYS = "SIDEWAYS"
    MIXED = "MIXED"


@dataclass(frozen=True)
class RegimeConfig:
    """All tunable parameters in one place."""

    # --- range box -------------------------------------------------------
    min_bars: int = 10              # shortest box that counts as sideways
    max_bars: int = 120             # longest box searched (~6 months)
    max_width_atr: float = 3.5      # box height limit, in ATRs of closing range
    max_drift_ratio: float = 0.5    # fitted rise through the box / box height
    min_swings: int = 2             # top<->bottom crossings required
    zone: float = 0.25              # top/bottom fraction of the box that counts as "touching"
    breakout_bars: int = 3          # recent bars that must not have escaped the box
    breakout_buffer_atr: float = 0.5

    # --- indicators ------------------------------------------------------
    atr_period: int = 14            # Wilder ATR / DI period
    ema_fast: int = 20
    ema_slow: int = 50
    slope_window: int = 10
    net_window: int = 20
    direction_min: int = 3          # of 5 directional votes

    # --- data requirements -----------------------------------------------
    warmup_bars: int = 60           # leading bars dropped while indicators converge
    min_bars_total: int = 120       # minimum clean bars accepted

    def __post_init__(self) -> None:
        for name in (
            "min_bars", "max_bars", "min_swings", "breakout_bars", "atr_period",
            "ema_fast", "ema_slow", "slope_window", "net_window", "warmup_bars",
            "min_bars_total",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.max_width_atr <= 0 or self.breakout_buffer_atr < 0:
            raise ValueError("max_width_atr must be > 0 and breakout_buffer_atr >= 0")
        if not 0 < self.max_drift_ratio <= 1:
            raise ValueError("max_drift_ratio must be in (0, 1]")
        if not 0 < self.zone < 0.5:
            raise ValueError("zone must be in (0, 0.5)")
        if self.min_bars <= self.breakout_bars:
            raise ValueError("min_bars must exceed breakout_bars")
        if self.max_bars < self.min_bars:
            raise ValueError("max_bars must be >= min_bars")
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be smaller than ema_slow")
        if not 1 <= self.direction_min <= 5:
            raise ValueError("direction_min must be in 1..5")
        if self.min_bars_total <= self.warmup_bars + self.min_bars:
            raise ValueError("min_bars_total must exceed warmup_bars + min_bars")


@dataclass(frozen=True)
class BoxFit:
    """The range box found for one bar."""

    bars: int
    lo: float
    hi: float
    width_atr: float
    drift_ratio: float
    swings: int


@dataclass(frozen=True)
class RegimeResult:
    symbol: str
    as_of: str
    close: float
    state: Regime
    bars_in_state: int
    direction_score: int
    box: BoxFit | None
    box_start: str | None
    reason: str

    def to_dict(self) -> dict:
        data = asdict(self)
        data["state"] = self.state.value
        return data


# --------------------------------------------------------------------------- #
# Data access
# --------------------------------------------------------------------------- #
def normalise_symbol(symbol: str) -> str:
    """'shyammetl' -> 'SHYAMMETL.NS'. Symbols that already carry a suffix or '^' are kept."""
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("Empty symbol")
    if sym.startswith("^") or "." in sym:
        return sym
    return f"{sym}.NS"


def fetch_ohlc(symbol: str, period: str = "2y") -> pd.DataFrame:
    """Download daily OHLC for an NSE symbol via yfinance."""
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise DataFetchError("yfinance is not installed: pip install yfinance") from exc

    ticker = normalise_symbol(symbol)
    LOG.debug("Fetching %s (period=%s)", ticker, period)
    try:
        df = yf.Ticker(ticker).history(
            period=period, interval="1d", auto_adjust=False, actions=False
        )
    except Exception as exc:  # network / yfinance internals vary widely
        raise DataFetchError(f"Download failed for {ticker}: {exc}") from exc

    if df is None or df.empty:
        raise DataFetchError(f"No data returned for {ticker}. Check the NSE symbol.")
    return df


def _prepare(df: pd.DataFrame, cfg: RegimeConfig) -> pd.DataFrame:
    """Validate and clean an OHLC frame (never mutates the caller's data)."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise InsufficientDataError(f"Missing required columns: {missing}")

    out = df[list(REQUIRED_COLUMNS)].astype(float).copy()
    out = out.replace([np.inf, -np.inf], np.nan).dropna()
    out = out[(out > 0).all(axis=1)]
    out = out[~out.index.duplicated(keep="last")].sort_index()

    if len(out) < cfg.min_bars_total:
        raise InsufficientDataError(
            f"Only {len(out)} clean bars available; need at least {cfg.min_bars_total}."
        )
    return out


# --------------------------------------------------------------------------- #
# Indicators
# --------------------------------------------------------------------------- #
def _rma(series: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing (RMA)."""
    return series.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def _true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["Close"].shift(1)
    return pd.concat(
        [
            df["High"] - df["Low"],
            (df["High"] - prev_close).abs(),
            (df["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)


def _count_swings(segment: np.ndarray, lo: float, hi: float, zone: float) -> int:
    """Number of times price travels between the top and bottom zone of the box."""
    height = hi - lo
    labels = np.where(
        segment >= hi - zone * height, 1, np.where(segment <= lo + zone * height, -1, 0)
    )
    labels = labels[labels != 0]
    if labels.size < 2:
        return 0
    return int(np.count_nonzero(labels[1:] != labels[:-1]))


def find_box(close: np.ndarray, t: int, atr: float, cfg: RegimeConfig) -> BoxFit | None:
    """
    Longest window ending at bar `t` that qualifies as a range box, or None.
    Uses closes up to and including `t` only (no look-ahead).
    """
    if not np.isfinite(atr) or atr <= 0:
        return None
    n = min(cfg.max_bars, t + 1)
    if n < cfg.min_bars:
        return None

    y = close[t::-1][:n]                    # y[0] = today, y[k] = k bars ago
    c_max = np.maximum.accumulate(y)
    c_min = np.minimum.accumulate(y)
    height = c_max - c_min
    k = np.arange(n, dtype=float)
    w = k + 1.0                             # window length for index k

    # OLS slope of close vs bar index for every window length at once (cumulative sums).
    s_y = np.cumsum(y)
    s_ky = np.cumsum(k * y)
    s_k = w * (w - 1.0) / 2.0
    s_kk = (w - 1.0) * w * (2.0 * w - 1.0) / 6.0
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = (w * s_ky - s_k * s_y) / (w * s_kk - s_k**2)
        width_atr = height / atr
        drift = np.abs(slope) * (w - 1.0) / height

    ok = (w >= cfg.min_bars) & (height > 0) & (width_atr <= cfg.max_width_atr)
    ok &= drift <= cfg.max_drift_ratio

    # Breakout guard: the last g closes must lie inside the box of the earlier bars.
    g = cfg.breakout_bars
    old_max = np.full(n, np.nan)
    old_min = np.full(n, np.nan)
    old_max[g:] = np.maximum.accumulate(y[g:])
    old_min[g:] = np.minimum.accumulate(y[g:])
    buf = cfg.breakout_buffer_atr * atr
    with np.errstate(invalid="ignore"):
        ok &= (y[:g].max() <= old_max + buf) & (y[:g].min() >= old_min - buf)

    for i in np.flatnonzero(ok)[::-1]:      # longest window first
        swings = _count_swings(y[: i + 1], c_min[i], c_max[i], cfg.zone)
        if swings >= cfg.min_swings:
            return BoxFit(
                bars=int(i + 1),
                lo=float(c_min[i]),
                hi=float(c_max[i]),
                width_atr=float(width_atr[i]),
                drift_ratio=float(drift[i]),
                swings=swings,
            )
    return None


# --------------------------------------------------------------------------- #
# Series classification
# --------------------------------------------------------------------------- #
def classify_series(df: pd.DataFrame, cfg: RegimeConfig | None = None) -> pd.DataFrame:
    """
    Classify every bar. Each row uses only data up to that bar (no look-ahead).
    Warm-up bars are dropped.
    """
    cfg = cfg or RegimeConfig()
    data = _prepare(df, cfg)
    close, high, low = data["Close"], data["High"], data["Low"]
    n = cfg.atr_period

    tr = _true_range(data)
    atr = _rma(tr, n).replace(0.0, np.nan)

    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    plus_di = 100.0 * _rma(plus_dm, n) / atr
    minus_di = 100.0 * _rma(minus_dm, n) / atr

    ema_fast = close.ewm(span=cfg.ema_fast, adjust=False).mean()
    ema_slow = close.ewm(span=cfg.ema_slow, adjust=False).mean()
    slope_atr = (ema_fast - ema_fast.shift(cfg.slope_window)) / cfg.slope_window / atr
    net_change = close.diff(cfg.net_window)

    # Range-box search, one bar at a time (each bar sees only its own past).
    closes = close.to_numpy()
    atrs = atr.to_numpy()
    dates = data.index
    size = len(data)
    box_bars = np.zeros(size, dtype=int)
    box_lo = np.full(size, np.nan)
    box_hi = np.full(size, np.nan)
    box_width = np.full(size, np.nan)
    box_drift = np.full(size, np.nan)
    box_swings = np.zeros(size, dtype=int)
    for t in range(size):
        fit = find_box(closes, t, atrs[t], cfg)
        if fit is not None:
            box_bars[t] = fit.bars
            box_lo[t], box_hi[t] = fit.lo, fit.hi
            box_width[t], box_drift[t], box_swings[t] = fit.width_atr, fit.drift_ratio, fit.swings

    feats = pd.DataFrame(
        {
            "close": close,
            "atr": atr,
            "ema_fast": ema_fast,
            "ema_slow": ema_slow,
            "plus_di": plus_di,
            "minus_di": minus_di,
            "net_change": net_change,
            "slope_atr": slope_atr,
            "box_bars": box_bars,
            "box_lo": box_lo,
            "box_hi": box_hi,
            "box_width_atr": box_width,
            "box_drift": box_drift,
            "box_swings": box_swings,
        },
        index=dates,
    )
    feats["sideways"] = feats["box_bars"] > 0

    start_pos = np.arange(size) - box_bars + 1
    feats["box_start"] = np.where(
        box_bars > 0, dates[np.clip(start_pos, 0, size - 1)].strftime("%Y-%m-%d"), ""
    )

    feats["direction_score"] = (
        np.sign(feats["ema_fast"] - feats["ema_slow"])
        + np.sign(feats["close"] - feats["ema_slow"])
        + np.sign(feats["plus_di"] - feats["minus_di"])
        + np.sign(feats["net_change"])
        + np.sign(feats["slope_atr"])
    )
    score = feats["direction_score"]
    feats["state"] = np.select(
        [feats["sideways"], score >= cfg.direction_min, score <= -cfg.direction_min],
        [Regime.SIDEWAYS.value, Regime.UPTREND.value, Regime.DOWNTREND.value],
        default=Regime.MIXED.value,
    )

    needed = ["atr", "plus_di", "minus_di", "slope_atr", "net_change"]
    feats = feats.iloc[cfg.warmup_bars :].dropna(subset=needed)
    if feats.empty:
        raise InsufficientDataError(
            "No bars with valid indicators after warm-up (flat or illiquid price series?)."
        )
    return feats


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def classify(
    df: pd.DataFrame, symbol: str = "", cfg: RegimeConfig | None = None
) -> RegimeResult:
    """Classify the latest bar of an OHLC DataFrame."""
    cfg = cfg or RegimeConfig()
    feats = classify_series(df, cfg)
    last = feats.iloc[-1]
    state = Regime(last["state"])

    run_id = (feats["state"] != feats["state"].shift(1)).cumsum()
    bars_in_state = int((run_id == run_id.iloc[-1]).sum())
    score = int(last["direction_score"])

    box: BoxFit | None = None
    if bool(last["sideways"]):
        box = BoxFit(
            bars=int(last["box_bars"]),
            lo=float(last["box_lo"]),
            hi=float(last["box_hi"]),
            width_atr=float(last["box_width_atr"]),
            drift_ratio=float(last["box_drift"]),
            swings=int(last["box_swings"]),
        )
        reason = (
            f"close contained in {box.lo:,.2f}-{box.hi:,.2f} for {box.bars} bars "
            f"(height {box.width_atr:.1f} ATR, drift ratio {box.drift_ratio:.2f}, "
            f"{box.swings} swings)"
        )
    elif state is Regime.MIXED:
        reason = f"no confirmed range; direction score {score:+d} lacks consensus"
    else:
        reason = f"no confirmed range; direction score {score:+d} (need |score| >= {cfg.direction_min})"

    return RegimeResult(
        symbol=symbol,
        as_of=pd.Timestamp(feats.index[-1]).strftime("%Y-%m-%d"),
        close=float(last["close"]),
        state=state,
        bars_in_state=bars_in_state,
        direction_score=score,
        box=box,
        box_start=str(last["box_start"]) or None,
        reason=reason,
    )


def analyse_symbol(
    symbol: str, period: str = "2y", cfg: RegimeConfig | None = None
) -> RegimeResult:
    """Fetch data for an NSE symbol and classify it."""
    ticker = normalise_symbol(symbol)
    return classify(fetch_ohlc(ticker, period), symbol=ticker, cfg=cfg)


HISTORY_COLUMNS = (
    "close", "state", "sideways",
    "box_start", "box_bars", "box_lo", "box_hi", "box_width_atr", "box_drift", "box_swings",
    "direction_score", "bars_in_state",
    "atr", "ema_fast", "ema_slow", "plus_di", "minus_di", "net_change", "slope_atr",
)
HISTORY_CONSOLE_COLUMNS = (
    "close", "state", "sideways",
    "box_lo", "box_hi", "box_bars", "box_start", "direction_score",
)


def build_history(
    df: pd.DataFrame, cfg: RegimeConfig | None = None, days: int = 365
) -> pd.DataFrame:
    """
    Day-by-day output for the last `days` calendar days, indexed by date.

    Every row is exactly what `classify()` would have returned on that day
    (no look-ahead).
    """
    if days <= 0:
        raise ValueError("days must be positive")
    cfg = cfg or RegimeConfig()
    feats = classify_series(df, cfg)

    run_id = (feats["state"] != feats["state"].shift(1)).cumsum()
    feats["bars_in_state"] = run_id.groupby(run_id).cumcount() + 1

    cutoff = feats.index[-1] - pd.Timedelta(days=days)
    if feats.index[0] > cutoff:
        LOG.warning(
            "Only %d calendar days of classified history are available (requested %d). "
            "Use a longer --period to get more.",
            (feats.index[-1] - feats.index[0]).days, days,
        )
    out = feats.loc[feats.index > cutoff, list(HISTORY_COLUMNS)].copy()
    out["sideways"] = out["sideways"].astype(int)
    for col in ("direction_score", "box_bars", "box_swings"):
        out[col] = out[col].astype(int)
    out.index = out.index.strftime("%Y-%m-%d")
    out.index.name = "date"
    return out.round(4)


def write_history_csv(history: pd.DataFrame, ticker: str, out_dir: str | Path = ".") -> Path:
    """Write the history frame to <out_dir>/<TICKER>_regime_history.csv and return the path."""
    path = Path(out_dir) / f"{ticker}_regime_history.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    history.to_csv(path)
    return path


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def format_report(r: RegimeResult) -> str:
    lines = [
        f"{r.symbol}  |  as of {r.as_of}  |  close {r.close:,.2f}",
        f"Verdict        : {r.state.value}  (current state for {r.bars_in_state} bars)",
        f"Why            : {r.reason}",
        f"Direction score: {r.direction_score:+d} / 5",
    ]
    if r.box is not None:
        pos = (r.close - r.box.lo) / (r.box.hi - r.box.lo) * 100.0
        lines.append(
            f"Range box      : {r.box.lo:,.2f} - {r.box.hi:,.2f}, since {r.box_start} "
            f"(close is at {pos:.0f}% of the box)"
        )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Classify NSE stocks as SIDEWAYS / UPTREND / DOWNTREND / MIXED."
    )
    p.add_argument("symbols", nargs="+", help="NSE symbols, e.g. SHYAMMETL KOPRAN (.NS is added)")
    p.add_argument("--period", default="2y", help="yfinance history period (default: 2y)")
    p.add_argument("--json", action="store_true", help="emit JSON instead of text")
    p.add_argument("--history", action="store_true",
                   help="print/write the verdict for every day instead of just the latest")
    p.add_argument("--days", type=int, default=365,
                   help="calendar days of history with --history (default: 365)")
    p.add_argument("--output", choices=("console", "csv", "both"), default="console",
                   help="where --history output goes (default: console)")
    p.add_argument("--out-dir", default=".", help="folder for CSV files (default: current)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.history and args.json:
        parser.error("--json cannot be combined with --history")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    results: list[dict] = []
    exit_code = 0
    for symbol in args.symbols:
        if args.history:
            try:
                ticker = normalise_symbol(symbol)
                hist = build_history(fetch_ohlc(ticker, args.period), days=args.days)
            except (RegimeError, ValueError) as exc:
                LOG.error("%s: %s", symbol, exc)
                exit_code = 1
                continue
            if args.output in ("console", "both"):
                print(f"{ticker} - daily regime, last {args.days} days ({len(hist)} bars)")
                print(hist[list(HISTORY_CONSOLE_COLUMNS)].to_string(na_rep=""), end="\n\n")
            if args.output in ("csv", "both"):
                print(f"Wrote {write_history_csv(hist, ticker, args.out_dir)}")
            continue
        try:
            res = analyse_symbol(symbol, period=args.period)
        except (RegimeError, ValueError) as exc:
            LOG.error("%s: %s", symbol, exc)
            results.append({"symbol": symbol, "error": str(exc)})
            exit_code = 1
            continue
        results.append(res.to_dict())
        if not args.json:
            print(format_report(res), end="\n\n")

    if args.json:
        print(json.dumps(results, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
