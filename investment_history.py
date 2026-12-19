"""Local audit records for 4-hour scans and investment decisions."""

import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from zerodha_session import DATABASE_FILE

IST = ZoneInfo("Asia/Kolkata")


def timestamp() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATABASE_FILE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_FILE)
    try:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS auto_invest_orders (
                scan_key TEXT NOT NULL, symbol TEXT NOT NULL, quantity INTEGER NOT NULL,
                state TEXT NOT NULL, order_id TEXT, error TEXT, created_at TEXT NOT NULL,
                PRIMARY KEY (scan_key, symbol)
            );
            CREATE TABLE IF NOT EXISTS investment_scan_runs (
                id INTEGER PRIMARY KEY, scanned_at TEXT NOT NULL, candle_start TEXT NOT NULL,
                output_path TEXT NOT NULL, state TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS investment_scan_results (
                run_id INTEGER NOT NULL, symbol TEXT NOT NULL, status TEXT, error TEXT,
                candle_start TEXT, candle_state TEXT,
                FOREIGN KEY (run_id) REFERENCES investment_scan_runs(id)
            );
            CREATE TABLE IF NOT EXISTS investment_decisions (
                id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, scan_key TEXT NOT NULL,
                symbol TEXT NOT NULL, decision TEXT NOT NULL, detail TEXT
            );
            CREATE TABLE IF NOT EXISTS investment_exposure (
                symbol TEXT PRIMARY KEY, first_seen_at TEXT NOT NULL, source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS investment_order_status (
                order_id TEXT PRIMARY KEY, status TEXT NOT NULL, filled_quantity INTEGER NOT NULL,
                observed_at TEXT NOT NULL
            );
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(investment_scan_results)")}
        for column in ("candle_start", "candle_state"):
            if column not in columns:
                connection.execute(f"ALTER TABLE investment_scan_results ADD COLUMN {column} TEXT")
        connection.commit()
    except Exception:
        connection.close()
        raise
    return connection


def record_scan(
    candle_start: str,
    output_path: Path,
    results: list[tuple[str, str | None, str | None]],
    candle_details: dict[str, tuple[str, str]] | None = None,
) -> None:
    connection = connect()
    try:
        failures = sum(error is not None for _, _, error in results)
        state = "complete" if not failures else "partial" if failures < len(results) else "failed"
        with connection:
            cursor = connection.execute(
                "INSERT INTO investment_scan_runs (scanned_at, candle_start, output_path, state) "
                "VALUES (?, ?, ?, ?)",
                (timestamp(), candle_start, str(output_path), state),
            )
            details = candle_details or {}
            connection.executemany(
                "INSERT INTO investment_scan_results "
                "(run_id, symbol, status, error, candle_start, candle_state) VALUES (?, ?, ?, ?, ?, ?)",
                [(cursor.lastrowid, *row, *details.get(row[0], (None, None))) for row in results],
            )
    finally:
        connection.close()


def record_decision(
    connection: sqlite3.Connection, key: str, symbol: str, decision: str, detail: str = ""
) -> None:
    connection.execute(
        "INSERT INTO investment_decisions (recorded_at, scan_key, symbol, decision, detail) "
        "VALUES (?, ?, ?, ?, ?)",
        (timestamp(), key, symbol, decision, detail),
    )
