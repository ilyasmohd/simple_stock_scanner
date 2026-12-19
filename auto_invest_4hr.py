#!/usr/bin/env python3
"""Submit Zerodha buy orders from a 4-hour screener CSV."""

import argparse
import csv
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime, time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo

import investment_history
from investment_portfolio import read_snapshot
from zerodha_buy import get_kite_client, get_order_variety, normalize_nse_symbol, place_equity_buy_order

AUTO_INVEST_DIR = Path(__file__).resolve().parent / "auto_invest"
IST = ZoneInfo("Asia/Kolkata")
SCAN_FILENAME = re.compile(r"screener_4hr_(\d{4}-\d{2}-\d{2})_(1315|1530)\.csv", re.I)
BSE_WARNING = (
    "Warning: BSE holdings, positions, and orders are not checked for duplicates. "
    "Check Kite manually."
)


def scan_path(args: argparse.Namespace, now: datetime) -> Path:
    if args.csv:
        if args.date or args.session:
            raise ValueError("--csv cannot be combined with --date or --session.")
        return Path(args.csv)
    if args.date:
        try:
            scan_date = date.fromisoformat(args.date)
        except ValueError as error:
            raise ValueError("--date must be a valid YYYY-MM-DD date.") from error
        if scan_date.isoformat() != args.date:
            raise ValueError("--date must use YYYY-MM-DD format.")
        if not args.session:
            raise ValueError("--date requires --session (1315 or 1530).")
    else:
        scan_date = now.date()
    session = args.session
    if session is None:
        if now.time() >= clock_time(13, 15):
            session = "1530"
        else:
            session = "1315"
    return AUTO_INVEST_DIR / f"screener_4hr_{scan_date.isoformat()}_{session}.csv"


def read_symbols(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("CSV must have unique symbol and status headers.")
        if not {"symbol", "status"}.issubset(reader.fieldnames):
            raise ValueError("CSV must contain symbol and status columns.")
        symbols = []
        seen = set()
        for line, row in enumerate(reader, start=2):
            if None in row or not row.get("symbol") or not row.get("status"):
                raise ValueError(f"CSV line {line}: missing or extra fields.")
            symbol = normalize_nse_symbol(row["symbol"])
            status = row["status"].strip().upper()
            if status not in {"BUY", "STRONG_BUY"}:
                raise ValueError(f"CSV line {line}: unsupported status {status!r}.")
            if symbol in seen:
                raise ValueError(f"CSV line {line}: duplicate symbol {symbol}.")
            symbols.append(symbol)
            seen.add(symbol)
    return symbols


def scan_key(path: Path) -> str:
    # Standard screener filenames identify the same scan even if copied elsewhere.
    match = SCAN_FILENAME.fullmatch(path.name)
    if match:
        return f"4hr:{match.group(1)}:{match.group(2)}"
    return f"file:{os.path.normcase(str(path.resolve()))}"


def open_order_db() -> sqlite3.Connection:
    return investment_history.connect()


def reserve_order(
    connection: sqlite3.Connection, key: str, symbol: str, qty: int, allow_reentry: bool = False
) -> str:
    connection.execute("BEGIN IMMEDIATE")
    try:
        if connection.execute(
            "SELECT 1 FROM auto_invest_orders WHERE scan_key=? AND symbol=?", (key, symbol)
        ).fetchone():
            decision = "already_attempted"
        elif connection.execute(
            """SELECT 1 FROM auto_invest_orders o
               LEFT JOIN investment_order_status s ON s.order_id=o.order_id
               WHERE o.symbol=? AND (
                   o.state IN ('pending', 'unknown') OR
                   (o.state='accepted' AND
                    (s.status IS NULL OR UPPER(s.status) NOT IN ('COMPLETE', 'CANCELLED', 'REJECTED')))
               )""", (symbol,),
        ).fetchone():
            decision = "unresolved_attempt"
        elif not allow_reentry and (
            connection.execute("SELECT 1 FROM investment_exposure WHERE symbol=?", (symbol,)).fetchone()
            or connection.execute("SELECT 1 FROM auto_invest_orders WHERE symbol=?", (symbol,)).fetchone()
        ):
            decision = "reentry_approval_required"
        else:
            connection.execute(
                "INSERT INTO auto_invest_orders (scan_key, symbol, quantity, state, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (key, symbol, qty, investment_history.timestamp()),
            )
            decision = "reserved"
        investment_history.record_decision(connection, key, symbol, decision)
        connection.commit()
        return decision
    except Exception:
        connection.rollback()
        raise


def save_snapshot(connection: sqlite3.Connection, snapshot) -> None:
    with connection:
        connection.executemany(
            "INSERT OR IGNORE INTO investment_exposure (symbol, first_seen_at, source) VALUES (?, ?, ?)",
            [(symbol, investment_history.timestamp(), "broker") for symbol in snapshot.observed],
        )
        for order in snapshot.orders:
            order_id = order.get("order_id")
            if not isinstance(order_id, str) or not order_id:
                raise ValueError("Kite returned an order without an order ID.")
            if not connection.execute(
                "SELECT 1 FROM auto_invest_orders WHERE order_id=?", (order_id,)
            ).fetchone():
                continue
            status = order.get("status")
            filled = order.get("filled_quantity")
            if not isinstance(status, str) or not status.strip() or isinstance(filled, bool) or not isinstance(filled, int) or filled < 0:
                raise ValueError(f"Kite returned an invalid status for order {order_id}.")
            connection.execute(
                "INSERT INTO investment_order_status (order_id, status, filled_quantity, observed_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(order_id) DO UPDATE SET "
                "status=excluded.status, filled_quantity=excluded.filled_quantity, observed_at=excluded.observed_at",
                (order_id, status, filled, investment_history.timestamp()),
            )


def export_report(path: Path) -> None:
    from openpyxl import Workbook

    if path.suffix.lower() != ".xlsx":
        raise ValueError("The report filename must end in .xlsx.")
    if not investment_history.DATABASE_FILE.is_file():
        raise ValueError("No investment history database exists yet.")
    connection = open_order_db()
    try:
        workbook = Workbook()
        workbook.remove(workbook.active)
        queries = [
            ("Scans", "SELECT r.scanned_at, r.candle_start AS scan_window_start, r.state, s.symbol, "
                      "s.status, s.error, r.output_path, s.candle_start AS signal_candle_start, s.candle_state "
                      "FROM investment_scan_runs r JOIN investment_scan_results s ON s.run_id=r.id "
                      "ORDER BY r.id DESC, s.rowid"),
            ("Decisions", "SELECT recorded_at, scan_key, symbol, decision, detail FROM investment_decisions ORDER BY id DESC"),
            ("Exposure", "SELECT symbol, first_seen_at, source FROM investment_exposure ORDER BY symbol"),
            ("Orders", "SELECT o.created_at, o.scan_key, o.symbol, o.quantity, o.state, o.order_id, o.error, "
                       "s.status, s.filled_quantity, s.observed_at FROM auto_invest_orders o "
                       "LEFT JOIN investment_order_status s ON s.order_id=o.order_id ORDER BY o.created_at DESC"),
        ]
        for title, sql in queries:
            sheet = workbook.create_sheet(title)
            cursor = connection.execute(sql)
            sheet.append([item[0] for item in cursor.description])
            for row in cursor:
                sheet.append([
                    "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value
                    for value in row
                ])
        with path.open("xb") as file:
            workbook.save(file)
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Submit BUY orders from a 4-hour screener CSV.")
    parser.add_argument("--date", help="Scan date YYYY-MM-DD; requires --session.")
    parser.add_argument("--session", choices=("1315", "1530"), help="Scan-window end label in IST.")
    parser.add_argument("--csv", metavar="FILE", help="Explicit screener CSV path.")
    parser.add_argument("--qty", type=int, default=1, help="Shares per symbol (default: 1).")
    parser.add_argument("--dry-run", action="store_true", help="Validate and display orders without submitting them.")
    parser.add_argument("--allow-reentry", action="append", default=[], metavar="SYMBOL",
                        help="Approve a new entry for this symbol after personally checking prior orders.")
    parser.add_argument("--report", metavar="FILE.xlsx", help="Export history to a new Excel file.")
    parser.add_argument("--refresh-status", action="store_true", help="Refresh tracked orders from today's Kite order book.")
    parser.add_argument("--resolve-uncertain", metavar="SYMBOL",
                        help="After manually checking Kite, mark this symbol's uncertain attempts reconciled.")
    args = parser.parse_args(argv)
    if args.qty <= 0:
        parser.error("--qty must be a positive whole number")

    if args.report or args.refresh_status or args.resolve_uncertain:
        if args.csv or args.date or args.session or args.dry_run or args.allow_reentry or args.qty != 1:
            parser.error("History operations cannot be combined with scan or order options.")
        if args.resolve_uncertain and (args.report or args.refresh_status):
            parser.error("--resolve-uncertain must be used on its own.")
        try:
            if args.refresh_status or args.resolve_uncertain:
                if args.resolve_uncertain:
                    print(BSE_WARNING, file=sys.stderr)
                symbol = normalize_nse_symbol(args.resolve_uncertain) if args.resolve_uncertain else None
                client = get_kite_client()
                snapshot = read_snapshot(client)
                connection = open_order_db()
                try:
                    save_snapshot(connection, snapshot)
                    if symbol:
                        if symbol in snapshot.held or symbol in snapshot.pending:
                            raise ValueError(f"{symbol} is currently held or has a pending buy; cannot reconcile.")
                        with connection:
                            cursor = connection.execute(
                                "UPDATE auto_invest_orders SET state='reconciled' "
                                "WHERE symbol=? AND (state IN ('pending', 'unknown') OR "
                                "(state='accepted' AND (order_id NOT IN "
                                "(SELECT order_id FROM investment_order_status "
                                "WHERE UPPER(status) IN ('COMPLETE', 'CANCELLED', 'REJECTED')))))",
                                (symbol,),
                            )
                            if not cursor.rowcount:
                                raise ValueError(f"No uncertain attempts recorded for {symbol}.")
                            connection.execute(
                                "INSERT OR IGNORE INTO investment_exposure (symbol, first_seen_at, source) "
                                "VALUES (?, ?, 'manual reconciliation')",
                                (symbol, investment_history.timestamp()),
                            )
                            investment_history.record_decision(
                                connection, "manual", symbol, "uncertain_reconciled",
                                "User confirmed manual reconciliation in Kite.",
                            )
                        print(f"Marked {cursor.rowcount} uncertain attempt(s) for {symbol} reconciled.")
                    else:
                        print("Refreshed tracked orders present in today's Kite order book.")
                finally:
                    connection.close()
            if args.report:
                export_report(Path(args.report))
                print(f"History exported to {args.report}")
        except Exception as error:
            print(f"History operation failed: {error}", file=sys.stderr)
            return 1
        return 0

    try:
        path = scan_path(args, datetime.now(IST))
        symbols = read_symbols(path)
        approvals = {normalize_nse_symbol(symbol) for symbol in args.allow_reentry}
        if approvals - set(symbols):
            raise ValueError("Every --allow-reentry symbol must appear in the selected CSV.")
    except (OSError, UnicodeError, csv.Error, ValueError) as error:
        print(f"Error reading screener results: {error}", file=sys.stderr)
        return 1

    print(f"Scan: {path} | quantity per symbol: {args.qty}")
    if not symbols:
        print("No BUY or STRONG_BUY stocks in the CSV; no orders submitted.")
        return 0
    print(BSE_WARNING, file=sys.stderr)
    if args.dry_run:
        for symbol in symbols:
            print(f"DRY RUN: BUY {args.qty} {symbol}")
        print("No orders submitted; broker holdings, orders, and prior attempts were not checked.")
        return 0

    try:
        client = get_kite_client()
        get_order_variety(client)
        connection = open_order_db()
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        print(f"Cannot prepare orders: {error}", file=sys.stderr)
        return 1

    placed = failed = skipped = duplicates = 0
    last_submission = None
    key = scan_key(path)
    try:
        for symbol in symbols:
            try:
                snapshot = read_snapshot(client)
                save_snapshot(connection, snapshot)
            except Exception as error:
                with connection:
                    investment_history.record_decision(connection, key, symbol, "broker_check_failed", str(error))
                print(f"Portfolio check failed for {symbol}: {error}. No further orders submitted.", file=sys.stderr)
                failed += 1
                break
            if symbol in snapshot.held or symbol in snapshot.pending:
                reason = "held_or_filled_today" if symbol in snapshot.held else "buy_pending"
                with connection:
                    investment_history.record_decision(connection, key, symbol, reason)
                print(f"Skipped {symbol}: {reason}.")
                skipped += 1
                continue
            reservation = reserve_order(connection, key, symbol, args.qty, symbol in approvals)
            if reservation != "reserved":
                print(f"Skipped {symbol}: {reservation}; check Kite and history.")
                skipped += 1
                duplicates += 1
                continue
            if last_submission is not None:
                time.sleep(max(0, 0.11 - (time.monotonic() - last_submission)))
            last_submission = time.monotonic()
            try:
                order_id = place_equity_buy_order(symbol=symbol, qty=args.qty, kite_client=client)
                if not isinstance(order_id, str) or not order_id.strip():
                    raise ValueError("Kite returned no valid order ID.")
            except Exception as error:
                with connection:
                    connection.execute(
                        "UPDATE auto_invest_orders SET state='unknown', error=? WHERE scan_key=? AND symbol=?",
                        (str(error), key, symbol),
                    )
                    investment_history.record_decision(connection, key, symbol, "unknown", str(error))
                failed += 1
                print(f"Order outcome unknown for {symbol}: {error}. Check Kite before any retry.", file=sys.stderr)
                continue
            with connection:
                connection.execute(
                    "UPDATE auto_invest_orders SET state='accepted', order_id=? WHERE scan_key=? AND symbol=?",
                    (str(order_id), key, symbol),
                )
                investment_history.record_decision(connection, key, symbol, "accepted", order_id)
            placed += 1
            print(f"BUY order accepted for {symbol}: order_id={order_id}; execution not confirmed.")
    except (OSError, sqlite3.Error) as error:
        print(f"Order tracking failed: {error}. Check Kite and the tracking database before retrying.", file=sys.stderr)
        return 1
    finally:
        connection.close()

    print(f"\nSummary: {placed} accepted, {failed} failed or unknown, {skipped} skipped.")
    return 1 if failed or duplicates else 0


if __name__ == "__main__":
    sys.exit(main())
