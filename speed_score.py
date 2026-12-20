"""Speed Score: how fast a stock is moving upward on daily bars (0-100).

Each component is scaled on a fixed, stock-independent range, so a score does
not depend on which other stocks are on the page. Components follow standard
technical-analysis measures:

    weight  component                    0 points   100 points
    30      10-day ATR velocity          <= 0       >= 5 ATR   (net 10-day change / ATR14)
    20      20-day ATR velocity          <= 0       >= 7 ATR   (net 20-day change / ATR14)
    20      Efficiency Ratio (20)        <= 0.10    >= 0.50    (Kaufman; 0 unless the move is up)
    15      ADX(14), +DI above -DI       <= 15      >= 40      (Wilder; 0 unless +DI > -DI)
    15      Relative volume (5d / 50d)   <= 0.8x    >= 1.8x

ATR-normalised velocity makes stocks of different price and volatility
comparable. The Efficiency Ratio separates a clean trend from a noisy one, ADX
confirms trend strength, and relative volume confirms participation. If volume is
unavailable, the remaining weights are rescaled. The score measures upward speed:
a falling stock scores near zero.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

ATR_PERIOD = 14
MIN_BARS = 35
FAST_THRESHOLD = 70
MODERATE_THRESHOLD = 40

# name -> (weight, value at 0 points, value at 100 points)
COMPONENTS: dict[str, tuple[float, float, float]] = {
    "velocity_10": (30.0, 0.0, 5.0),
    "velocity_20": (20.0, 0.0, 7.0),
    "efficiency": (20.0, 0.10, 0.50),
    "adx": (15.0, 15.0, 40.0),
    "rel_volume": (15.0, 0.8, 1.8),
}


def _wilder(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()


def _directional_adx(high: pd.Series, low: pd.Series, close: pd.Series) -> tuple[float, float, float]:
    """Return the latest ATR, ADX and (+DI minus -DI) using Wilder smoothing."""
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    atr = _wilder(true_range, ATR_PERIOD)
    plus_di = 100.0 * _wilder(plus_dm, ATR_PERIOD) / atr
    minus_di = 100.0 * _wilder(minus_dm, ATR_PERIOD) / atr
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx = _wilder(dx.dropna(), ATR_PERIOD)
    return (
        float(atr.iloc[-1]),
        float(adx.iloc[-1]) if len(adx) else float("nan"),
        float(plus_di.iloc[-1] - minus_di.iloc[-1]),
    )


def _scale(value: float, low: float, high: float) -> float:
    return float(np.clip((value - low) / (high - low), 0.0, 1.0)) * 100.0


def compute_speed_score(ohlcv: pd.DataFrame) -> dict[str, Any] | None:
    """Return the score, label and raw metrics, or None when data is insufficient."""
    if ohlcv is None or not {"high", "low", "close"}.issubset(ohlcv.columns):
        return None
    data = ohlcv.apply(pd.to_numeric, errors="coerce").dropna(subset=["high", "low", "close"])
    if len(data) < MIN_BARS:
        return None
    high, low, close = data["high"], data["low"], data["close"]
    atr, adx, di_spread = _directional_adx(high, low, close)
    if not np.isfinite(atr) or atr <= 0:
        return None

    last = float(close.iloc[-1])
    net_10 = last - float(close.iloc[-11])
    net_20 = last - float(close.iloc[-21])
    path_20 = float(close.diff().abs().tail(20).sum())
    efficiency = abs(net_20) / path_20 if path_20 > 0 else 0.0

    metrics: dict[str, float] = {
        "velocity_10": net_10 / atr,
        "velocity_20": net_20 / atr,
        "efficiency": efficiency,
    }
    if np.isfinite(adx):
        metrics["adx"] = adx
    if "volume" in data.columns and len(data) >= 50:
        volume = data["volume"]
        average_50 = float(volume.tail(50).mean())
        average_5 = float(volume.tail(5).mean())
        if np.isfinite(average_50) and np.isfinite(average_5) and average_50 > 0:
            metrics["rel_volume"] = average_5 / average_50

    # Trend-quality measures only earn points when the move is upward.
    scored = dict(metrics)
    if net_20 <= 0:
        scored["efficiency"] = 0.0
    if "adx" in scored and di_spread <= 0:
        scored["adx"] = 0.0

    total_weight = sum(COMPONENTS[name][0] for name in scored)
    score = sum(
        COMPONENTS[name][0] * _scale(value, *COMPONENTS[name][1:])
        for name, value in scored.items()
    ) / total_weight
    score = int(round(score))
    label = "Fast" if score >= FAST_THRESHOLD else "Moderate" if score >= MODERATE_THRESHOLD else "Slow"
    return {"score": score, "label": label, "metrics": metrics}


def describe_speed_metrics(metrics: dict[str, float]) -> str:
    """Format the raw metrics for a tooltip."""
    parts = [
        f"10-day move {metrics['velocity_10']:+.1f} ATR",
        f"20-day move {metrics['velocity_20']:+.1f} ATR",
        f"efficiency {metrics['efficiency']:.2f}",
    ]
    if "adx" in metrics:
        parts.append(f"ADX {metrics['adx']:.0f}")
    if "rel_volume" in metrics:
        parts.append(f"volume {metrics['rel_volume']:.1f}x")
    return " · ".join(parts)
