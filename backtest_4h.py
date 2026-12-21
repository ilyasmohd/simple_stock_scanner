#!/usr/bin/env python3
"""
backtest_4h.py
==============

Replay the 4-hour BUY / STRONG_BUY screener rules on past data for the stocks marked
Invested in the 'Invested Stocks' sheet, and compare optional speed / volume filters.

Rules replayed (same numbers the app uses, see application_settings.json):

    entry   close of a 4h bar whose stock_status is BUY or STRONG_BUY, while flat
    stop    entry - atr_multiplier * daily ATR(atr_period_days)  (ATR of the previous day)
    target  entry + risk_reward_ratio * (entry - stop)
    exit    first 4h bar that touches the stop or the target; if one bar touches both,
            the stop is assumed to hit first; a gap through the stop exits at the open
    open    trades still running at the last bar are marked at the last close

Results are in R (1R = the risk between entry and stop), so they do not depend on
position size. Every indicator is causal, so each bar only uses data up to that bar.

    python backtest_4h.py
    python backtest_4h.py --symbols AZAD BOSCHLTD --cost-pct 0.25 --csv trades.csv

Yahoo Finance only provides about two years of hourly data, so that is the history
tested. Slippage, partial fills and the real 13:15 scan on a forming candle are not modelled.
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from long_indicator import fetch_ohlcv, run_for_symbol
from screener_4hr import load_invested_from_xlsx
from speed_score import compute_speed_score

BUY_STATUSES = {"BUY", "STRONG_BUY"}
SPEED_MIN = 40
UP_VOLUME_MIN = 50
VOLUME_WINDOW = 20


def load_settings() -> dict:
    path = Path(__file__).resolve().parent / "application_settings.json"
    return json.loads(path.read_text(encoding="utf-8"))


def daily_atr(symbol: str, period: int) -> pd.Series:
    daily = fetch_ohlcv(symbol, "1d", "5y")
    prev_close = daily["close"].shift(1)
    true_range = pd.concat(
        [daily["high"] - daily["low"], (daily["high"] - prev_close).abs(), (daily["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = true_range.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    return atr.shift(1)  # only completed days are known during the next session


def prepare_symbol(symbol: str, period: int) -> pd.DataFrame:
    """One row per 4h bar with price, signal, speed and volume columns."""
    result = run_for_symbol(f"NSE:{symbol}", timeframe="4h")
    base = result.attrs["base_ohlcv"].reindex(result.index)
    close = base["close"].astype(float)
    volume = base["volume"].astype(float)

    change = close.diff()
    up_volume = volume.where(change > 0, 0.0).rolling(VOLUME_WINDOW).sum()
    down_volume = volume.where(change < 0, 0.0).rolling(VOLUME_WINDOW).sum()
    atr = daily_atr(f"NSE:{symbol}", period)
    atr = atr.reindex(base.index.normalize(), method="ffill")

    frame = pd.DataFrame({
        "open": base["open"], "high": base["high"], "low": base["low"], "close": close,
        "status": result["stock_status"],
        "atr": atr.to_numpy(),
        "bar_up": change > 0,
        "up_vol_pct": 100.0 * up_volume / (up_volume + down_volume).replace(0.0, np.nan),
        "speed": np.nan,
    }, index=base.index)

    ohlcv = result.attrs["base_ohlcv"]
    for position in np.flatnonzero(frame["status"].isin(BUY_STATUSES).to_numpy()):
        score = compute_speed_score(ohlcv.iloc[: position + 1])
        if score:
            frame.iloc[position, frame.columns.get_loc("speed")] = score["score"]
    return frame


def simulate(frame: pd.DataFrame, entry_ok: pd.Series, multiplier: float, reward: float, cost_pct: float) -> list[dict]:
    high, low, open_, close = (frame[c].to_numpy(float) for c in ("high", "low", "open", "close"))
    atr = frame["atr"].to_numpy(float)
    ok = entry_ok.to_numpy(bool)
    trades, i, n = [], 0, len(frame)
    while i < n - 1:
        if not ok[i] or not np.isfinite(atr[i]) or atr[i] <= 0:
            i += 1
            continue
        entry = close[i]
        risk = multiplier * atr[i]
        stop, target = entry - risk, entry + reward * risk
        exit_price, exit_at, state = close[-1], n - 1, "open"
        for j in range(i + 1, n):
            if low[j] <= stop:
                exit_price, exit_at, state = min(stop, open_[j]), j, "stop"
                break
            if high[j] >= target:
                exit_price, exit_at, state = target, j, "target"
                break
        cost = entry * cost_pct / 100.0
        trades.append({
            "entry_time": frame.index[i], "exit_time": frame.index[exit_at], "entry": entry,
            "stop": stop, "target": target, "exit": exit_price, "state": state,
            "bars_held": exit_at - i, "r": (exit_price - entry - cost) / risk,
        })
        i = exit_at + 1
    return trades


def summarise(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"trades": 0}
    wins = trades[trades["r"] > 0]["r"]
    losses = trades[trades["r"] <= 0]["r"]
    middle = trades["entry_time"].min() + (trades["entry_time"].max() - trades["entry_time"].min()) / 2
    first, second = trades[trades["entry_time"] <= middle], trades[trades["entry_time"] > middle]
    return {
        "trades": len(trades),
        "open": int((trades["state"] == "open").sum()),
        "win_%": round(100.0 * len(wins) / len(trades)),
        "avg_win_R": round(wins.mean(), 2) if len(wins) else 0.0,
        "avg_loss_R": round(losses.mean(), 2) if len(losses) else 0.0,
        "expectancy_R": round(trades["r"].mean(), 2),
        "total_R": round(trades["r"].sum(), 1),
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else float("inf"),
        "avg_bars": round(trades["bars_held"].mean(), 1),
        "exp_R_1st_half": round(first["r"].mean(), 2) if len(first) else None,
        "exp_R_2nd_half": round(second["r"].mean(), 2) if len(second) else None,
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Backtest the 4h BUY rules with optional speed/volume filters.")
    p.add_argument("--symbols", nargs="+", help="Symbols to test (default: Invested Stocks sheet)")
    p.add_argument("--cost-pct", type=float, default=0.25, help="Round-trip cost %% of entry price (default 0.25)")
    p.add_argument("--csv", help="Write every simulated trade to this CSV file")
    return p


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    warnings.filterwarnings("ignore")
    settings = load_settings()
    multiplier, reward = float(settings["atr_multiplier"]), float(settings["risk_reward_ratio"])
    period = int(settings["atr_period_days"])
    symbols = sorted(s.upper() for s in args.symbols) if args.symbols else sorted(load_invested_from_xlsx())

    frames, failed = {}, {}
    for symbol in symbols:
        try:
            frames[symbol] = prepare_symbol(symbol, period)
        except Exception as exc:
            failed[symbol] = str(exc)
    if not frames:
        print("No data could be loaded.", file=sys.stderr)
        return 1

    variants = {
        "A BUY + STRONG_BUY (current rules)": lambda f: f["status"].isin(BUY_STATUSES),
        "B STRONG_BUY only": lambda f: f["status"] == "STRONG_BUY",
        f"C A + speed >= {SPEED_MIN}": lambda f: f["status"].isin(BUY_STATUSES) & (f["speed"] >= SPEED_MIN),
        f"D A + UP bar + up_vol_pct_20bar >= {UP_VOLUME_MIN}": lambda f: (
            f["status"].isin(BUY_STATUSES) & f["bar_up"] & (f["up_vol_pct"] >= UP_VOLUME_MIN)
        ),
        "E A + speed and up-volume filters": lambda f: (
            f["status"].isin(BUY_STATUSES) & (f["speed"] >= SPEED_MIN)
            & f["bar_up"] & (f["up_vol_pct"] >= UP_VOLUME_MIN)
        ),
    }

    all_trades, summaries = [], {}
    for name, rule in variants.items():
        rows = []
        for symbol, frame in frames.items():
            for trade in simulate(frame, rule(frame), multiplier, reward, args.cost_pct):
                rows.append({"variant": name, "symbol": symbol, **trade})
        table = pd.DataFrame(rows)
        all_trades.append(table)
        summaries[name] = summarise(table) if not table.empty else {"trades": 0}

    print(f"Stocks tested: {len(frames)} of {len(symbols)}   4h bars from "
          f"{min(f.index[0] for f in frames.values()):%Y-%m-%d} to {max(f.index[-1] for f in frames.values()):%Y-%m-%d}")
    print(f"Stop = {multiplier} x daily ATR({period}), target = {reward}R, cost = {args.cost_pct}% round trip")
    if failed:
        print("Skipped: " + ", ".join(f"{s} ({m[:60]})" for s, m in failed.items()))
    print()
    print(pd.DataFrame(summaries).T.to_string())

    baseline = all_trades[0]
    if not baseline.empty:
        by_symbol = baseline.groupby("symbol")["r"].agg(trades="count", total_R="sum", expectancy_R="mean").round(2)
        print("\nCurrent rules (A) by stock:")
        print(by_symbol.sort_values("total_R", ascending=False).to_string())

    if args.csv:
        pd.concat(all_trades, ignore_index=True).to_csv(args.csv, index=False)
        print(f"\nTrades written to {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
