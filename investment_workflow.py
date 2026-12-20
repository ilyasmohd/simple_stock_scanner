"""Reviewable, persistent 4-hour investment batches."""

from __future__ import annotations

import csv
import math
import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

import investment_history
import yfinance as yf
from auto_invest_4hr import normalize_nse_symbol, read_symbols
from screener_4hr import scan_4h_window

ROOT = Path(__file__).resolve().parent
MONITOR_LOCK = threading.Lock()


@contextmanager
def monitor_file_lock():
    """Prevent multiple dashboard processes from advancing the same batch."""
    path = ROOT / "auto_invest" / "investment-monitor.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        lock_file.seek(0)
        if not lock_file.read(1):
            lock_file.write(b"0")
            lock_file.flush()
        lock_file.seek(0)
        if sys.platform == "win32":
            import msvcrt
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def connect() -> sqlite3.Connection:
    db = investment_history.connect()
    db.row_factory = sqlite3.Row
    try:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS investment_batches (
                id TEXT PRIMARY KEY, scan_key TEXT NOT NULL, scan_run_id INTEGER NOT NULL,
                created_at TEXT NOT NULL, balance REAL NOT NULL, state TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', discount REAL NOT NULL DEFAULT 2,
                account_id TEXT NOT NULL DEFAULT '', price_source TEXT NOT NULL DEFAULT 'zerodha'
            );
            CREATE TABLE IF NOT EXISTS investment_batch_items (
                batch_id TEXT NOT NULL, symbol TEXT NOT NULL, signal TEXT NOT NULL,
                price REAL NOT NULL, atr REAL NOT NULL, stop REAL NOT NULL,
                target REAL NOT NULL, quantity INTEGER NOT NULL, tick REAL NOT NULL,
                sector TEXT NOT NULL, industry TEXT NOT NULL, notes TEXT NOT NULL,
                candle_start TEXT, candle_state TEXT,
                selected INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'review',
                order_id TEXT, fill_quantity INTEGER, fill_price REAL, fill_date TEXT,
                gtt_id TEXT, error TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (batch_id, symbol)
            );
            """
        )
        db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(investment_batches)")}
        if "account_id" not in columns:
            db.execute("ALTER TABLE investment_batches ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
        if "price_source" not in columns:
            db.execute("ALTER TABLE investment_batches ADD COLUMN price_source TEXT NOT NULL DEFAULT 'zerodha'")
        item_columns = {row["name"] for row in db.execute("PRAGMA table_info(investment_batch_items)")}
        for column in ("candle_start", "candle_state"):
            if column not in item_columns:
                db.execute(f"ALTER TABLE investment_batch_items ADD COLUMN {column} TEXT")
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def _positive(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} is invalid.")
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{label} is invalid.") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} must be positive and finite.")
    return number


def cash_balance(client) -> float:
    data = client.margins("equity")
    if not isinstance(data, dict) or not isinstance(data.get("available"), dict):
        raise ValueError("Kite returned no valid equity available balance.")
    return _positive(data["available"].get("live_balance"), "Equity available balance")


def broker_account(client) -> str:
    profile = client.profile()
    account = profile.get("user_id") if isinstance(profile, dict) else None
    if not isinstance(account, str) or not account.strip():
        raise ValueError("Kite returned no valid account ID.")
    return account.strip()


def yahoo_quote_price(symbol: str) -> float:
    metadata = yf.Ticker(f"{symbol}.NS").get_history_metadata()
    if metadata.get("symbol") != f"{symbol}.NS":
        raise ValueError(f"Yahoo returned no matching quote for {symbol}.")
    return _positive(metadata.get("regularMarketPrice"), f"{symbol} Yahoo quote")


def quote_prices(client, symbols: list[str], source: str = "zerodha") -> dict[str, float]:
    if not symbols:
        return {}
    if source == "yfinance":
        return {symbol: yahoo_quote_price(symbol) for symbol in symbols}
    if source != "zerodha":
        raise ValueError(f"Unsupported investment price source: {source}")
    quotes = client.quote(*[f"NSE:{symbol}" for symbol in symbols])
    if not isinstance(quotes, dict):
        raise ValueError("Kite returned invalid quotes.")
    prices = {}
    for symbol in symbols:
        quote = quotes.get(f"NSE:{symbol}")
        if not isinstance(quote, dict):
            raise ValueError(f"Kite returned no quote for {symbol}.")
        prices[symbol] = _positive(quote.get("last_price"), f"{symbol} quote")
    return prices


def round_down(value: float, tick: float) -> float:
    unit = Decimal(str(tick))
    rounded = (Decimal(str(value)) / unit).to_integral_value(rounding=ROUND_FLOOR) * unit
    return _positive(rounded, "Tick-rounded price")


def validate_signal_candle(start: str | None, state: str | None, now: datetime) -> None:
    if not start or state not in {"forming", "completed"}:
        raise ValueError("The scan has no valid signal candle metadata; run a new review.")
    try:
        candle = datetime.fromisoformat(start)
    except (TypeError, ValueError) as exc:
        raise ValueError("The scan has invalid signal candle metadata; run a new review.") from exc
    if candle.tzinfo is None:
        raise ValueError("The scan candle has no timezone; run a new review.")
    candle = candle.astimezone(investment_history.IST)
    now = now.astimezone(investment_history.IST)
    if candle > now or (now.date() - candle.date()).days > 3:
        raise ValueError("The signal candle is in the future or over 3 calendar days old; run a new review.")


def _validate_scan(run_id: int, output: Path, window, now: datetime) -> list[tuple[str, str]]:
    symbols = read_symbols(output)
    with output.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    signals = [(normalize_nse_symbol(row["symbol"]), row["status"].strip().upper()) for row in rows]
    if [symbol for symbol, _ in signals] != symbols:
        raise ValueError("The scan output changed while being read.")
    db = connect()
    try:
        run = db.execute(
            "SELECT id, candle_start, state FROM investment_scan_runs WHERE id=? AND output_path=?",
            (run_id, str(output)),
        ).fetchone()
        if not run or run["state"] not in {"complete", "partial"} or run["candle_start"] != window.isoformat():
            raise ValueError("The successful scan does not match the current scan window.")
        expected = db.execute(
            "SELECT symbol, status, candle_start, candle_state FROM investment_scan_results WHERE run_id=? "
            "AND error IS NULL AND status IN ('BUY', 'STRONG_BUY')", (run["id"],),
        ).fetchall()
        for row in expected:
            validate_signal_candle(row["candle_start"], row["candle_state"], now)
        expected_pairs = [(normalize_nse_symbol(row["symbol"]), row["status"]) for row in expected]
        if sorted(expected_pairs) != sorted(signals):
            raise ValueError("Scan output does not match its recorded results.")
        return signals
    finally:
        db.close()


def run_scan() -> tuple[int, str, list[tuple[str, str]]]:
    """Run into a unique file and bind successful output to its scan record."""
    now = datetime.now(investment_history.IST)
    window, close_label = scan_4h_window(now)
    scan_id = uuid.uuid4().hex
    output = ROOT / "auto_invest" / "reviews" / f"{scan_id}.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [sys.executable, str(ROOT / "screener_4hr.py"), "--csv", str(output)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=1800, check=False,
        encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise ValueError(f"Scan failed. {result.stderr.strip()[-3000:]}")
    db = connect()
    try:
        run = db.execute(
            "SELECT id FROM investment_scan_runs WHERE output_path=? ORDER BY id DESC LIMIT 1",
            (str(output),),
        ).fetchone()
    finally:
        db.close()
    if not run:
        raise ValueError("The scan has no recorded results.")
    signals = _validate_scan(run["id"], output, window, now)
    current_window, _ = scan_4h_window(datetime.now(investment_history.IST))
    if current_window != window:
        raise ValueError("A new 4-hour scan window began during the scan; run it again.")
    return run["id"], f"4hr:{window:%Y-%m-%d}:{close_label}", signals


def scan_details(run_id: int) -> dict:
    """Return recorded buy signals and scan errors without broker access."""
    db = connect()
    try:
        run = db.execute(
            "SELECT id, scanned_at, state, output_path FROM investment_scan_runs WHERE id=?",
            (run_id,),
        ).fetchone()
        if not run or run["state"] not in {"complete", "partial"}:
            raise ValueError("Successful scan not found.")
        if Path(run["output_path"]).resolve().parent != (ROOT / "auto_invest" / "reviews").resolve():
            raise ValueError("Scan was not created by the investment review.")
        signals = [
            dict(row) for row in db.execute(
                "SELECT symbol, status, candle_start, candle_state FROM investment_scan_results "
                "WHERE run_id=? AND error IS NULL AND status IN ('BUY', 'STRONG_BUY') ORDER BY symbol",
                (run_id,),
            )
        ]
        errors = [
            dict(row) for row in db.execute(
                "SELECT symbol, error FROM investment_scan_results "
                "WHERE run_id=? AND error IS NOT NULL ORDER BY symbol", (run_id,),
            )
        ]
        return {"id": run["id"], "scanned_at": run["scanned_at"],
                "state": run["state"], "signals": signals, "errors": errors}
    finally:
        db.close()


def latest_scan_details() -> dict:
    db = connect()
    try:
        rows = db.execute(
            "SELECT id, output_path, candle_start, scanned_at FROM investment_scan_runs "
            "WHERE state IN ('complete', 'partial') ORDER BY id DESC"
        )
        directory = (ROOT / "auto_invest" / "reviews").resolve()
        try:
            run = next((row for row in rows
                        if Path(row["output_path"]).resolve().parent == directory), None)
        finally:
            rows.close()
    finally:
        db.close()
    if run is None:
        return {}
    try:
        window = datetime.fromisoformat(run["candle_start"])
        scanned = datetime.fromisoformat(run["scanned_at"])
    except (TypeError, ValueError) as exc:
        raise ValueError("The recorded scan has an invalid time. Run the screener again.") from exc
    if scanned.tzinfo is None or window.tzinfo is None:
        raise ValueError("The recorded scan has no timezone. Run the screener again.")
    _validate_scan(run["id"], Path(run["output_path"]), window, scanned)
    return scan_details(run["id"])


def validate_scan_age(run_id: int, now: datetime, hours: int, same_day: bool = False) -> None:
    db = connect()
    try:
        run = db.execute("SELECT scanned_at FROM investment_scan_runs WHERE id=?", (run_id,)).fetchone()
    finally:
        db.close()
    if not run:
        raise ValueError("Scan not found. Run the screener again.")
    try:
        scanned = datetime.fromisoformat(run["scanned_at"])
    except (TypeError, ValueError) as exc:
        raise ValueError("Scan time is invalid. Run the screener again.") from exc
    if scanned.tzinfo is None:
        raise ValueError("Scan time has no timezone. Run the screener again.")
    scanned = scanned.astimezone(investment_history.IST)
    if scanned > now or now - scanned > timedelta(hours=hours) or (same_day and scanned.date() != now.date()):
        raise ValueError("The scan has expired. Run the screener again.")


def load_review_scan(run_id: int) -> tuple[int, str, list[tuple[str, str]]]:
    """Revalidate a recent scan and its CSV before preparing a purchase review."""
    db = connect()
    try:
        run = db.execute(
            "SELECT output_path FROM investment_scan_runs WHERE id=?", (run_id,)
        ).fetchone()
    finally:
        db.close()
    if not run:
        raise ValueError("Scan not found. Run the screener again.")
    output = Path(run["output_path"])
    if output.resolve().parent != (ROOT / "auto_invest" / "reviews").resolve():
        raise ValueError("Scan was not created by the investment review.")
    now = datetime.now(investment_history.IST)
    validate_scan_age(run_id, now, 1, same_day=True)
    window, label = scan_4h_window(now)
    signals = _validate_scan(run_id, output, window, now)
    return run_id, f"4hr:{window:%Y-%m-%d}:{label}", signals


def get_batch(batch_id: str) -> dict:
    db = connect()
    try:
        row = db.execute("SELECT * FROM investment_batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            raise ValueError("Investment review not found.")
        batch = dict(row)
        batch["items"] = [
            dict(item) for item in db.execute(
                "SELECT * FROM investment_batch_items WHERE batch_id=? ORDER BY symbol", (batch_id,)
            )
        ]
        batch["scan_errors"] = [
            dict(row) for row in db.execute(
                "SELECT symbol, error FROM investment_scan_results "
                "WHERE run_id=? AND error IS NOT NULL ORDER BY symbol", (batch["scan_run_id"],)
            )
        ]
        return batch
    finally:
        db.close()


def create_review(client, market_data, settings, classifications, details, scan_run_id: int | None = None) -> dict:
    """Capture one cash snapshot and calculate each candidate using that same snapshot."""
    from investment_portfolio import read_snapshot
    from auto_invest_4hr import save_snapshot

    db = connect()
    try:
        if db.execute(
            "SELECT 1 FROM investment_batches WHERE state IN ('active','halted') LIMIT 1"
        ).fetchone():
            raise ValueError("An investment batch needs monitoring or manual reconciliation first.")
    finally:
        db.close()
    run_id, key, signals = run_scan() if scan_run_id is None else load_review_scan(scan_run_id)
    account_id = broker_account(client)
    balance = cash_balance(client)
    snapshot = read_snapshot(client)
    symbols = [symbol for symbol, _ in signals]
    classifications = classifications(set(symbols))
    details = details()
    prices = quote_prices(client, symbols, settings.investment_price_source)
    instruments = client.instruments("NSE") if symbols else []
    if not isinstance(instruments, list):
        raise ValueError("Kite returned invalid NSE instrument data.")
    instrument_by_symbol = {
        row.get("tradingsymbol"): row for row in instruments
        if isinstance(row, dict) and row.get("exchange") == "NSE"
        and row.get("instrument_type") == "EQ"
    }
    batch_id = uuid.uuid4().hex
    items = []
    db = connect()
    try:
        save_snapshot(db, snapshot)
        recorded = {
            normalize_nse_symbol(row["symbol"]): (row["candle_start"], row["candle_state"])
            for row in db.execute(
                "SELECT symbol,candle_start,candle_state FROM investment_scan_results "
                "WHERE run_id=? AND error IS NULL AND status IN ('BUY', 'STRONG_BUY')",
                (run_id,),
            )
        }
        for symbol, signal in signals:
            try:
                candle_start, candle_state = recorded.get(symbol, (None, None))
                validate_signal_candle(candle_start, candle_state, datetime.now(investment_history.IST))
                data = market_data(symbol, settings=settings)
                price = prices[symbol]
                atr = _positive(data.get("atr"), f"{symbol} ATR")
                tick = _positive(instrument_by_symbol.get(symbol, {}).get("tick_size"), f"{symbol} tick size")
                stop = round_down(price - settings.atr_multiplier * atr, tick)
                if not math.isfinite(stop) or stop <= 0:
                    raise ValueError("ATR stop is not positive.")
                quantity = math.floor((balance * 0.01) / (price - stop))
                if quantity < 1:
                    raise ValueError("Risk budget is insufficient for one share.")
                state, error = "review", ""
                if symbol in snapshot.held or symbol in snapshot.pending:
                    state, error = "blocked", "Already held or has a pending buy."
                elif db.execute(
                    "SELECT 1 FROM investment_exposure WHERE symbol=? UNION ALL "
                    "SELECT 1 FROM auto_invest_orders WHERE symbol=? LIMIT 1", (symbol, symbol)
                ).fetchone():
                    state, error = "blocked", "Prior exposure or attempt; use manual re-entry procedure."
                notes = (
                    f"4h signal: {signal}; candle: {candle_start} ({candle_state}); "
                    f"review price ({settings.investment_price_source}): {price:.2f}; "
                    f"daily ATR({data['atr_period_days']}): {atr:.2f}; "
                    f"daily EMA10: {data['ema_10']:.2f}; daily EMA20: {data['ema_20']:.2f}; "
                    f"daily RSI14: {data.get('rsi_14') if data.get('rsi_14') is not None else 'unavailable'}."
                )
                items.append((batch_id, symbol, signal, price, atr, stop, price + 2 * (price - stop),
                              quantity, tick, classifications.get(symbol, {}).get("sector") or "Unknown",
                              details.get(symbol, {}).get("industry") or "Unknown", notes, state, error,
                              candle_start, candle_state))
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                items.append((batch_id, symbol, signal, prices[symbol], 0, 0, 0, 0, 0,
                              "Unknown", "Unknown", "", "blocked", str(exc), None, None))
        with db:
            db.execute(
                "INSERT INTO investment_batches (id,scan_key,scan_run_id,created_at,balance,state,account_id,price_source) "
                "VALUES (?,?,?,?,?,'review',?,?)",
                (batch_id, key, run_id, investment_history.timestamp(), balance, account_id,
                 settings.investment_price_source),
            )
            db.executemany(
                "INSERT INTO investment_batch_items (batch_id,symbol,signal,price,atr,stop,target,"
                "quantity,tick,sector,industry,notes,state,error,candle_start,candle_state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                items,
            )
    finally:
        db.close()
    return get_batch(batch_id)


def approve_batch(client, batch_id: str, selected: list[str], discount: float) -> dict:
    from zerodha_buy import get_order_variety

    if not selected or len(selected) != len(set(selected)):
        raise ValueError("Select one or more distinct stocks.")
    if isinstance(discount, bool) or not math.isfinite(discount) or not 0 <= discount < 100:
        raise ValueError("The GTT limit discount must be between 0 and 100 percent.")
    batch = get_batch(batch_id)
    if batch["state"] != "review":
        raise ValueError("This review was already submitted or is no longer available.")
    if not batch["account_id"] or broker_account(client) != batch["account_id"]:
        raise ValueError("The Zerodha account differs from the review account.")
    created = datetime.fromisoformat(batch["created_at"])
    now = datetime.now(investment_history.IST)
    if now - created > timedelta(hours=1) or now.date() != created.date():
        raise ValueError("This review has expired. Run the scan again.")
    validate_scan_age(batch["scan_run_id"], now, 1, same_day=True)
    window, close_label = scan_4h_window(now)
    if batch["scan_key"] != f"4hr:{window:%Y-%m-%d}:{close_label}":
        raise ValueError("A new scan window has begun. Run the scan again.")
    rows = {item["symbol"]: item for item in batch["items"]}
    if any(symbol not in rows or rows[symbol]["state"] != "review" for symbol in selected):
        raise ValueError("Only eligible stocks from this review can be approved.")
    get_order_variety(client)
    prices = quote_prices(client, selected, batch["price_source"])
    available = cash_balance(client)
    for symbol in selected:
        item = rows[symbol]
        validate_signal_candle(item["candle_start"], item["candle_state"], now)
        round_down(item["stop"] * (1 - discount / 100), item["tick"])
        if prices[symbol] <= item["stop"]:
            raise ValueError(f"{symbol} is at or below its proposed stop; run a new review.")
        if item["quantity"] * (prices[symbol] - item["stop"]) > batch["balance"] * 0.01:
            raise ValueError(f"{symbol} now exceeds its 1% risk budget; run a new review.")
    estimated = sum(rows[symbol]["quantity"] * prices[symbol] for symbol in selected)
    if estimated > min(batch["balance"], available):
        raise ValueError("Selected estimated cost exceeds available cash. Deselect stocks.")
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM investment_batches WHERE state IN ('active','halted') AND id<>?", (batch_id,)
        ).fetchone():
            raise ValueError("Another batch needs monitoring or manual reconciliation.")
        updated = db.execute(
            "UPDATE investment_batches SET state='active', discount=? WHERE id=? AND state='review'",
            (discount, batch_id),
        )
        if updated.rowcount != 1:
            raise ValueError("This review was already submitted.")
        for symbol in selected:
            db.execute(
                "UPDATE investment_batch_items SET selected=1,state='queued' WHERE batch_id=? AND symbol=?",
                (batch_id, symbol),
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return get_batch(batch_id)


def close_batch(batch_id: str) -> dict:
    """Stop the local monitor only after the user has checked Kite manually."""
    if not MONITOR_LOCK.acquire(blocking=False):
        raise ValueError("The monitor is processing an order; wait and try again.")
    try:
        with monitor_file_lock() as acquired:
            if not acquired:
                raise ValueError("The monitor is processing an order; wait and try again.")
            db = connect()
            try:
                with db:
                    changed = db.execute(
                        "UPDATE investment_batches SET state='closed_manual',error=? "
                        "WHERE id=? AND state IN ('active','halted')",
                        ("User stopped monitoring after acknowledging manual Kite reconciliation.", batch_id),
                    ).rowcount
                    if not changed:
                        raise ValueError("This batch is not active or halted.")
            finally:
                db.close()
    finally:
        MONITOR_LOCK.release()
    return get_batch(batch_id)


def _update(db, batch_id: str, symbol: str, state: str, error: str = "", **fields) -> None:
    allowed = {"order_id", "fill_quantity", "fill_price", "fill_date", "gtt_id"}
    if set(fields) - allowed:
        raise ValueError("Invalid investment state field.")
    assignments = ["state=?", "error=?"] + [f"{name}=?" for name in fields]
    db.execute(
        f"UPDATE investment_batch_items SET {', '.join(assignments)} WHERE batch_id=? AND symbol=?",
        [state, error, *fields.values(), batch_id, symbol],
    )


def _halt(db, batch_id: str, symbol: str, state: str, message: str) -> None:
    with db:
        _update(db, batch_id, symbol, state, message)
        db.execute("UPDATE investment_batches SET state='halted',error=? WHERE id=?", (message, batch_id))


def monitor_once(client_factory, save_fill) -> None:
    if not MONITOR_LOCK.acquire(blocking=False):
        return
    try:
        with monitor_file_lock() as acquired:
            if acquired:
                _monitor_once(client_factory, save_fill)
    finally:
        MONITOR_LOCK.release()


def _monitor_once(client_factory, save_fill) -> None:
    """Advance one approved order; never repeat an uncertain broker submission."""
    from auto_invest_4hr import reserve_order, save_snapshot
    from investment_portfolio import read_snapshot
    from zerodha_buy import place_equity_buy_order

    db = connect()
    try:
        batch = db.execute(
            "SELECT * FROM investment_batches WHERE state='active' ORDER BY created_at LIMIT 1"
        ).fetchone()
        if batch is None:
            return
        item = db.execute(
            "SELECT * FROM investment_batch_items WHERE batch_id=? AND selected=1 "
            "AND state<>'complete' ORDER BY CASE WHEN state='queued' THEN 1 ELSE 0 END,symbol LIMIT 1",
            (batch["id"],),
        ).fetchone()
        if item is None:
            with db:
                db.execute("UPDATE investment_batches SET state='complete',error='' WHERE id=?", (batch["id"],))
            return
        batch_id, symbol, state = batch["id"], item["symbol"], item["state"]
        if state in {"checking", "submitting", "gtt_submitting"}:
            _halt(db, batch_id, symbol, "unknown", "Submission was interrupted. Check Kite manually before any retry.")
            return
        try:
            client = client_factory()
            if not batch["account_id"] or broker_account(client) != batch["account_id"]:
                raise ValueError("The Zerodha account differs from the approved account.")
            if state == "queued":
                validate_signal_candle(item["candle_start"], item["candle_state"],
                                       datetime.now(investment_history.IST))
                if datetime.now(investment_history.IST) - datetime.fromisoformat(batch["created_at"]) > timedelta(hours=24):
                    raise ValueError("The approved scan is over 24 hours old; do not submit remaining buys.")
                validate_scan_age(batch["scan_run_id"], datetime.now(investment_history.IST), 24)
                with db:
                    changed = db.execute(
                        "UPDATE investment_batch_items SET state='checking' WHERE batch_id=? AND symbol=? AND state='queued'",
                        (batch_id, symbol),
                    ).rowcount
                if not changed:
                    return
                snapshot = read_snapshot(client)
                save_snapshot(db, snapshot)
                if symbol in snapshot.held or symbol in snapshot.pending:
                    raise ValueError("Already held or has a pending buy.")
                price = quote_prices(client, [symbol], batch["price_source"])[symbol]
                if price <= item["stop"] or item["quantity"] * (price - item["stop"]) > batch["balance"] * 0.01:
                    raise ValueError("Current price no longer fits the approved risk plan.")
                if price * item["quantity"] > cash_balance(client):
                    raise ValueError("Current estimated cost exceeds available cash.")
                decision = reserve_order(db, batch["scan_key"], symbol, item["quantity"])
                if decision != "reserved":
                    raise ValueError(f"Order blocked: {decision}.")
                with db:
                    _update(db, batch_id, symbol, "submitting")
                try:
                    order_id = place_equity_buy_order(symbol, item["quantity"], kite_client=client)
                    if not isinstance(order_id, str) or not order_id.strip():
                        raise ValueError("Kite returned no order ID.")
                except Exception as exc:
                    with db:
                        db.execute("UPDATE auto_invest_orders SET state='unknown',error=? WHERE scan_key=? AND symbol=?",
                                   (str(exc), batch["scan_key"], symbol))
                    _halt(db, batch_id, symbol, "unknown", f"Buy outcome unknown: {exc}. Check Kite.")
                    return
                with db:
                    db.execute("UPDATE auto_invest_orders SET state='accepted',order_id=? WHERE scan_key=? AND symbol=?",
                               (order_id, batch["scan_key"], symbol))
                    _update(db, batch_id, symbol, "waiting", order_id=order_id)
                return
            if state == "waiting":
                history = client.order_history(item["order_id"])
                if not isinstance(history, list) or not history or not isinstance(history[-1], dict):
                    raise ValueError("Kite returned no order history. Check Kite manually.")
                order = history[-1]
                status = str(order.get("status", "")).upper()
                if not status:
                    raise ValueError("Kite returned no order status.")
                filled = order.get("filled_quantity")
                if isinstance(filled, bool) or not isinstance(filled, int) or not 0 <= filled <= item["quantity"]:
                    raise ValueError("Kite returned invalid filled quantity.")
                with db:
                    db.execute(
                        "INSERT INTO investment_order_status (order_id,status,filled_quantity,observed_at) VALUES (?,?,?,?) "
                        "ON CONFLICT(order_id) DO UPDATE SET status=excluded.status,"
                        "filled_quantity=excluded.filled_quantity,observed_at=excluded.observed_at",
                        (item["order_id"], status, filled, investment_history.timestamp()),
                    )
                    db.execute("UPDATE investment_batches SET error='' WHERE id=?", (batch_id,))
                if filled and (status != "COMPLETE" or filled != item["quantity"]):
                    _halt(db, batch_id, symbol, "partial", f"Partial fill of {filled} shares. Check Kite and protect manually.")
                elif status == "COMPLETE" and filled == item["quantity"]:
                    price = _positive(order.get("average_price"), "Fill price")
                    filled_at = order.get("exchange_timestamp") or order.get("fill_timestamp")
                    if not isinstance(filled_at, datetime):
                        raise ValueError("Kite returned no valid fill timestamp.")
                    with db:
                        _update(db, batch_id, symbol, "filled", fill_quantity=filled,
                                fill_price=price, fill_date=filled_at.date().isoformat())
                    try:
                        updated_item = dict(db.execute(
                            "SELECT * FROM investment_batch_items WHERE batch_id=? AND symbol=?",
                            (batch_id, symbol),
                        ).fetchone())
                        save_fill(updated_item, dict(batch))
                    except Exception as exc:
                        with db:
                            db.execute("UPDATE investment_batches SET error=? WHERE id=?",
                                       (f"Tradebook needs attention: {exc}", batch_id))
                elif status in {"REJECTED", "CANCELLED"} or status == "COMPLETE":
                    _halt(db, batch_id, symbol, "failed", f"Buy order ended with status {status}, filled {filled}.")
                return
            if state == "filled":
                last = quote_prices(client, [symbol], batch["price_source"])[symbol]
                if last <= item["stop"] or item["fill_price"] <= item["stop"]:
                    raise ValueError("Price is at or below the stop. Protect the filled position manually.")
                limit = round_down(item["stop"] * (1 - batch["discount"] / 100), item["tick"])
                with db:
                    _update(db, batch_id, symbol, "gtt_submitting")
                try:
                    result = client.place_gtt(
                        trigger_type=client.GTT_TYPE_SINGLE, tradingsymbol=symbol,
                        exchange=client.EXCHANGE_NSE, trigger_values=[item["stop"]], last_price=last,
                        orders=[{"transaction_type": client.TRANSACTION_TYPE_SELL,
                                 "quantity": item["fill_quantity"], "price": limit,
                                 "order_type": client.ORDER_TYPE_LIMIT, "product": client.PRODUCT_CNC}],
                    )
                    trigger = result.get("trigger_id") if isinstance(result, dict) else None
                    if isinstance(trigger, bool) or not isinstance(trigger, int) or trigger <= 0:
                        raise ValueError("Kite returned no valid GTT ID.")
                except Exception as exc:
                    _halt(db, batch_id, symbol, "gtt_unknown", f"GTT outcome unknown: {exc}. Check Kite; position may be unprotected.")
                    return
                with db:
                    _update(db, batch_id, symbol, "gtt_check", gtt_id=str(trigger))
                return
            if state == "gtt_check":
                trigger = client.get_gtt(int(item["gtt_id"]))
                if not isinstance(trigger, dict) or trigger.get("status") != "active":
                    _halt(db, batch_id, symbol, "protection_failed",
                          "GTT is not active. Check Kite and protect the position.")
                    return
                condition = trigger.get("condition")
                orders = trigger.get("orders")
                if (trigger.get("type") != "single"
                    or not isinstance(condition, dict) or condition.get("tradingsymbol") != symbol
                    or condition.get("exchange") != "NSE" or condition.get("trigger_values") != [item["stop"]]
                    or not isinstance(orders, list) or len(orders) != 1
                    or not isinstance(orders[0], dict)
                    or orders[0].get("tradingsymbol") != symbol
                    or orders[0].get("exchange") != "NSE"
                    or orders[0].get("transaction_type") != "SELL"
                    or isinstance(orders[0].get("quantity"), bool)
                    or orders[0].get("quantity") != item["fill_quantity"]
                    or orders[0].get("product") != "CNC"
                    or orders[0].get("order_type") != "LIMIT"
                    or orders[0].get("price") != round_down(
                        item["stop"] * (1 - batch["discount"] / 100), item["tick"]
                    )):
                    _halt(db, batch_id, symbol, "protection_failed",
                          "GTT details do not match the filled position. Check Kite.")
                    return
                with db:
                    _update(db, batch_id, symbol, "protected")
                    db.execute("UPDATE investment_batches SET error='' WHERE id=?", (batch_id,))
                return
            if state == "protected":
                save_fill(dict(item), dict(batch))
                with db:
                    _update(db, batch_id, symbol, "complete")
                return
            raise ValueError(f"Unexpected investment state: {state}.")
        except Exception as exc:
            if state in {"waiting", "gtt_check"}:
                with db:
                    db.execute("UPDATE investment_batches SET error=? WHERE id=?",
                               (f"Monitor needs attention: {exc}", batch_id))
            else:
                _halt(db, batch_id, symbol, "attention", f"{exc}. Check Kite before continuing.")
    finally:
        db.close()
