"""FastAPI dashboard for monthly sector representation in the backtest CSV."""

from __future__ import annotations

import base64
import binascii
import html
import json
import logging
import math
import os
import re
import tempfile
import threading
import uuid
import webbrowser
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import pandas as pd
import uvicorn
import yfinance as yf
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from kiteconnect.exceptions import KiteException, TokenException
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel, Field
from requests.exceptions import RequestException
from yfinance.exceptions import YFException
from symbol_copy import SYMBOL_COPY_CSS, SYMBOL_COPY_SCRIPT, render_copy_button
from speed_score import compute_speed_score, describe_speed_metrics
from settings_store import (
    ApplicationSettings,
    load_application_settings,
    save_application_settings,
)
from zerodha_sell import get_kite_client
from zerodha_session import get_todays_access_token, router as zerodha_session_router


APP_HOST = "127.0.0.1"
APP_PORT = 8001
APP_URL = f"http://{APP_HOST}:{APP_PORT}"
ZERODHA_PORTFOLIO_PATH = "/zerodha-portfolio"
CSV_PATH = (
    Path(__file__).resolve().parent
    / "chartink_csv"
    / "Backtest Final-Stock-Selection-Screen.csv"
)
MASTERDATA_PATH = (
    Path(__file__).resolve().parent
    / "masterdata_excels"
    / "ticker-master-data.xlsx"
)
TRADEBOOK_IMAGES_PATH = Path(__file__).resolve().parent / "tradebook_images"
REQUIRED_COLUMNS = {"Date", "Symbol", "Sector"}
NOTES_SHEET_NAME = "Stock Notes"
IGNORED_SHEET_NAME = "Ignored Stocks"
INVESTED_SHEET_NAME = "Invested Stocks"
TRADEBOOK_SHEET_NAME = "Tradebook"
TRADEBOOK_EXITS_SHEET_NAME = "Tradebook Exits"
STOCK_SETUPS_SHEET_NAME = "Stock Setups"
STOCK_SETUP_LEGACY_HEADERS = [
    "Symbol",
    "Entry Price",
    "ATR",
    "Stop Loss",
    "Updated At",
]
STOCK_SETUP_LEGACY_PLAN_HEADERS = [
    "ATR Period (days)",
    "Risk per Share (1R)",
    "Reward per Share (2R)",
    "Expected Target Price (2:1)",
    "Target Move (%)",
    "Total Account Capital",
    "Max Account Risk (1%)",
    "Position Size (Shares)",
    "Total Capital Deployed",
    "Capital Deployed (%)",
    "Actual Rupee Risk",
    "Expected Profit at 2:1",
]
STOCK_SETUP_PLAN_HEADERS = [
    "ATR Period (days)",
    "Risk per Share (1R)",
    "Reward per Share",
    "Expected Target Price",
    "Target Move (%)",
    "Total Account Capital",
    "Max Account Risk (1%)",
    "Position Size (Shares)",
    "Total Capital Deployed",
    "Capital Deployed (%)",
    "Actual Rupee Risk",
    "Expected Profit",
]
STOCK_SETUP_PREVIOUS_HEADERS = [
    *STOCK_SETUP_LEGACY_HEADERS,
    *STOCK_SETUP_LEGACY_PLAN_HEADERS,
]
STOCK_SETUP_PREVIOUS_SAVED_HEADERS = [
    *STOCK_SETUP_PREVIOUS_HEADERS,
    "LTP",
]
STOCK_SETUP_HEADERS = [
    *STOCK_SETUP_LEGACY_HEADERS,
    *STOCK_SETUP_PLAN_HEADERS,
    "LTP",
]
STOCK_SETUP_COLUMN_WIDTHS = (
    18, 16, 14, 16, 28, 16, 20, 20, 25,
    16, 22, 22, 20, 22, 18, 19, 24, 16,
)
TRADEBOOK_BASE_HEADERS = [
    "Trade ID",
    "Symbol",
    "Buy Price",
    "Sector",
    "Industry",
    "Stop Loss",
    "R:R (reward multiple)",
    "Investment Amount",
    "Buy Date",
    "Screenshot",
    "Created At",
]
TRADEBOOK_TARGET_HEADERS = [*TRADEBOOK_BASE_HEADERS, "Target Price"]
TRADEBOOK_EXIT_HEADERS = [
    "Actual Buy Price",
    "Quantity",
    "Exit Price",
    "Exit Date",
    "Realized P&L",
    "Return (%)",
    "Plan Result",
]
TRADEBOOK_CORE_HEADERS = [*TRADEBOOK_TARGET_HEADERS, *TRADEBOOK_EXIT_HEADERS]
TRADEBOOK_NOTE_HEADERS = ["Notes"]
TRADEBOOK_LEGACY_NOTE_HEADERS = ["Trade Thesis", "Market Conditions"]
TRADEBOOK_LEGACY_HEADERS = [
    *TRADEBOOK_CORE_HEADERS,
    *TRADEBOOK_LEGACY_NOTE_HEADERS,
]
TRADEBOOK_HEADERS = [*TRADEBOOK_CORE_HEADERS, *TRADEBOOK_NOTE_HEADERS]
TRADEBOOK_EXITS_HEADERS = [
    "Exit ID",
    "Trade ID",
    "Exit Date",
    "Exit Quantity",
    "Exit Price",
    "Realized P&L",
    "Return (%)",
    "Plan Result",
    "Notes",
    "Created At",
]
NON_STOCK_SHEET_NAMES = {
    NOTES_SHEET_NAME,
    IGNORED_SHEET_NAME,
    INVESTED_SHEET_NAME,
    TRADEBOOK_SHEET_NAME,
    TRADEBOOK_EXITS_SHEET_NAME,
    STOCK_SETUPS_SHEET_NAME,
}
MAX_TRADEBOOK_IMAGE_BYTES = 8 * 1024 * 1024
MARKET_CAP_LABELS = {
    "largecap": "Large Cap",
    "midcap": "Mid Cap",
    "smallcap": "Small Cap",
}
SITE_NAV_CSS = """
.site-header {
  position:sticky; top:8px; z-index:30; display:flex; align-items:center;
  justify-content:space-between; gap:18px; padding:12px 15px;
  border:1px solid #ffffff20; border-radius:17px;
  background:radial-gradient(ellipse at 12% 0%,#34436a 0,transparent 43%),
    linear-gradient(120deg,#101b2d,#1b2942);
  box-shadow:0 12px 30px #14223d2b; backdrop-filter:blur(14px);
}
.site-header::after {
  position:absolute; right:18px; bottom:0; left:18px; height:1px;
  background:linear-gradient(90deg,transparent,#c5f36b80,transparent);
  content:"";
}
.site-brand {
  display:flex; flex:none; align-items:center; gap:10px;
  color:#f8faff; text-decoration:none;
}
.site-brand-mark {
  display:grid; width:40px; height:40px; place-items:center;
  border:1px solid #e4f9bd; border-radius:13px;
  color:#17243a; background:linear-gradient(140deg,#e1f9b5,#c5f36b);
  box-shadow:0 0 0 4px #c5f36b1c;
  font-size:15px; font-weight:900;
}
.site-brand-copy { display:grid; gap:1px; }
.site-brand-copy strong { color:#f8faff; font-size:14px; letter-spacing:.2px; }
.site-brand-copy small {
  color:#aebbd0; font-size:9px; font-weight:750; letter-spacing:1px;
  text-transform:uppercase;
}
.site-navigation {
  display:flex; flex:0 1 auto; flex-wrap:wrap; align-items:center;
  justify-content:flex-end; gap:4px; max-width:100%; padding:4px;
  border:1px solid #ffffff1f; border-radius:13px;
  background:#ffffff0b; box-shadow:inset 0 1px 0 #ffffff0a;
  backdrop-filter:blur(12px);
}
.site-nav-link,.site-nav-refresh {
  display:inline-flex; min-height:36px; align-items:center; justify-content:center;
  padding:0 12px; border:1px solid transparent; border-radius:9px;
  color:#d5deed; font-size:11px; font-weight:750; text-decoration:none;
  white-space:nowrap; transition:background .16s ease,color .16s ease,
  border-color .16s ease,transform .16s ease;
}
.site-nav-link:hover,.site-nav-refresh:hover {
  border-color:#ffffff26; color:#fff; background:#ffffff12;
}
.site-nav-link:focus-visible,.site-nav-refresh:focus-visible {
  outline:3px solid #c5f36b; outline-offset:2px;
}
.site-nav-link[aria-current="page"] {
  border-color:#e0f9b1; color:#17243a;
  background:linear-gradient(140deg,#e1f9b5,#c5f36b);
  box-shadow:0 4px 12px #c5f36b35;
}
.site-nav-refresh {
  margin-left:3px; border-color:#ffffff28; color:#eff4fc; background:#ffffff0a;
}
@media(max-width:980px) {
  .site-header { align-items:flex-start; flex-direction:column; gap:9px; }
  .site-navigation { width:100%; justify-content:flex-start; }
}
@media(max-width:600px) {
  .site-header { padding:10px; }
  .site-navigation { justify-content:center; gap:3px; }
  .site-nav-link,.site-nav-refresh { min-height:34px; padding:0 9px; font-size:10px; }
}
"""


def _render_primary_navigation(
    active_page: str, *, include_refresh: bool = False
) -> str:
    """Render the shared navigation links and mark the current page."""
    links = (
        ("dashboard", "Dashboard", "/"),
        ("weekly", "Weekly Rankings", "/weekly-sector-rankings"),
        ("shortlist", "Shortlist", "/short-listed-stocks"),
        ("setups", "Setup Planner", "/stock-setups"),
        ("tradebook", "Tradebook", "/tradebook"),
        ("portfolio", "Portfolio", ZERODHA_PORTFOLIO_PATH),
        ("settings", "Settings", "/application-settings"),
    )
    link_parts = []
    for key, label, href in links:
        current_page = " aria-current='page'" if key == active_page else ""
        link_parts.append(
            f'<a class="site-nav-link" href="{href}"{current_page}>{label}</a>'
        )
    link_html = "".join(link_parts)
    refresh_link = (
        '<a class="site-nav-refresh" href="/" title="Reload dashboard data">'
        "Refresh data</a>"
        if include_refresh
        else ""
    )
    return (
        '<header class="site-header">'
        '<a class="site-brand" href="/" aria-label="Stock Scanner home">'
        '<span class="site-brand-mark">S</span>'
        '<span class="site-brand-copy"><strong>Stock Scanner</strong>'
        "<small>Research workspace</small></span></a>"
        '<nav class="site-navigation" aria-label="Primary navigation">'
        f"{link_html}{refresh_link}</nav></header>"
    )

@asynccontextmanager
async def dashboard_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    start_investment_monitor()
    try:
        yield
    finally:
        stop_investment_monitor()


app = FastAPI(title="Sector Status Dashboard", lifespan=dashboard_lifespan)
app.include_router(zerodha_session_router)
MASTERDATA_WRITE_LOCK = threading.Lock()


class StockNoteUpdate(BaseModel):
    symbol: str
    note: str


class StockIgnoreUpdate(BaseModel):
    symbol: str
    ignored: bool


class StockInvestUpdate(BaseModel):
    symbol: str
    invested: bool


class StockSetupCreate(BaseModel):
    symbol: str = Field(max_length=40)
    entry_price: float = Field(gt=0)
    atr: float = Field(gt=0)
    account_capital: float = Field(gt=0)
    ltp: float = Field(gt=0)
    stop_loss: float | None = Field(default=None, gt=0)


class TradeRecordValidationError(ValueError):
    """Raised when a submitted trade record is invalid."""


class TradeRecordNotFoundError(LookupError):
    """Raised when a tradebook record does not exist."""


class TradeRecordAlreadyClosedError(ValueError):
    """Raised when attempting to close an already closed trade."""


class TradeScreenshotExistsError(ValueError):
    """Raised when a trade already has a screenshot."""


class TradeRecordCreate(BaseModel):
    symbol: str = Field(max_length=40)
    buy_price: float
    target_price: float
    sector: str = Field(max_length=120)
    industry: str = Field(max_length=120)
    stop_loss: float
    investment_amount: float
    buy_date: date
    notes: str = Field(default="", max_length=4000)
    screenshot_base64: str = Field(
        default="",
        max_length=(MAX_TRADEBOOK_IMAGE_BYTES * 4 // 3) + 4
    )


class TradeScreenshotCreate(BaseModel):
    screenshot_base64: str = Field(
        max_length=(MAX_TRADEBOOK_IMAGE_BYTES * 4 // 3) + 4
    )


class TradeExitCreate(BaseModel):
    actual_buy_price: float | None = Field(default=None, gt=0)
    position_quantity: int | None = Field(default=None, gt=0)
    exit_quantity: int = Field(gt=0)
    exit_price: float
    exit_date: date
    notes: str = Field(default="", max_length=4000)


def _render_tradingview_link(
    symbol: str, css_class: str = "", market_cap: str = ""
) -> str:
    """Render a stock symbol linked to its NSE TradingView chart."""
    escaped_symbol = html.escape(symbol, quote=True)
    rendered_symbol = escaped_symbol
    if market_cap:
        rendered_symbol += (
            f"<span class='ticker-market-cap'>{html.escape(market_cap)}</span>"
        )
    class_attribute = f" class='{css_class}'" if css_class else ""
    tradingview_symbol = quote(f"NSE:{symbol}", safe="")
    return (
        "<span class='copy-symbol-control'>"
        f"<a{class_attribute} "
        f"href='https://www.tradingview.com/chart/?symbol={tradingview_symbol}' "
        "target='_blank' rel='noopener noreferrer' "
        f"aria-label='Open {escaped_symbol} chart on TradingView'>"
        f"{rendered_symbol}</a>{render_copy_button(symbol)}</span>"
    )


def _load_symbol_sheet_values(
    masterdata_path: Path, sheet_name: str, value_header: str
) -> dict[str, Any]:
    """Read symbol-keyed values from a workbook worksheet."""
    workbook = load_workbook(masterdata_path, read_only=True, data_only=True)
    try:
        if sheet_name not in workbook.sheetnames:
            return {}
        worksheet = workbook[sheet_name]
        headers = {
            str(cell.value).strip().casefold(): cell.column
            for cell in worksheet[1]
            if cell.value is not None
        }
        value_key = value_header.casefold()
        if "symbol" not in headers or value_key not in headers:
            raise ValueError(
                f"The '{sheet_name}' worksheet must have Symbol and "
                f"{value_header} columns."
            )

        values: dict[str, Any] = {}
        for row in worksheet.iter_rows(min_row=2, values_only=True):
            raw_symbol = row[headers["symbol"] - 1]
            value = row[headers[value_key] - 1]
            symbol = str(raw_symbol or "").strip().upper()
            if not symbol or value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            if symbol in values:
                raise ValueError(
                    f"The '{sheet_name}' worksheet contains duplicate entries for {symbol}."
                )
            values[symbol] = value
        return values
    finally:
        workbook.close()


def load_stock_notes(
    masterdata_path: Path = MASTERDATA_PATH,
) -> dict[str, str]:
    """Load saved notes from the optional Stock Notes worksheet."""
    values = _load_symbol_sheet_values(masterdata_path, NOTES_SHEET_NAME, "Note")
    return {
        symbol: note
        for symbol, value in values.items()
        if (note := str(value).strip())
    }


def load_stock_ignores(masterdata_path: Path = MASTERDATA_PATH) -> set[str]:
    """Load symbols marked as ignored in the optional Ignored Stocks worksheet."""
    values = _load_symbol_sheet_values(
        masterdata_path, IGNORED_SHEET_NAME, "Ignored"
    )
    return {
        symbol
        for symbol, value in values.items()
        if value is True or str(value).strip().casefold() in {"true", "1", "yes"}
    }


def load_stock_investments(masterdata_path: Path = MASTERDATA_PATH) -> set[str]:
    """Load invested symbols from the optional Invested Stocks worksheet."""
    values = _load_symbol_sheet_values(
        masterdata_path, INVESTED_SHEET_NAME, "Invested"
    )
    return {
        symbol
        for symbol, value in values.items()
        if value is True or str(value).strip().casefold() in {"true", "1", "yes"}
    }


def load_stock_setups(
    masterdata_path: Path = MASTERDATA_PATH,
) -> list[dict[str, Any]]:
    """Load saved entry setups from the optional Stock Setups worksheet."""
    if not masterdata_path.is_file():
        raise FileNotFoundError(f"Master-data workbook not found: {masterdata_path}")

    workbook = load_workbook(masterdata_path, read_only=True, data_only=True)
    try:
        if STOCK_SETUPS_SHEET_NAME not in workbook.sheetnames:
            return []
        worksheet = workbook[STOCK_SETUPS_SHEET_NAME]
        headers = [str(cell.value or "").strip() for cell in worksheet[1]]
        if headers not in (
            STOCK_SETUP_LEGACY_HEADERS,
            STOCK_SETUP_PREVIOUS_HEADERS,
            STOCK_SETUP_PREVIOUS_SAVED_HEADERS,
            STOCK_SETUP_HEADERS,
        ):
            raise ValueError(
                f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet has unexpected columns."
            )
        header_indexes = {header: index for index, header in enumerate(headers)}

        setups = []
        seen_symbols = set()
        for row in worksheet.iter_rows(min_row=2, values_only=True):
            symbol = str(row[0] or "").strip().upper()
            if not symbol:
                continue
            if symbol in seen_symbols:
                raise ValueError(
                    f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet contains "
                    f"duplicate entries for {symbol}."
                )
            seen_symbols.add(symbol)
            try:
                entry_price, atr, stop_loss = (float(value) for value in row[1:4])
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"The setup for {symbol} contains an invalid price or ATR."
                ) from exc
            if any(
                not math.isfinite(value) or value <= 0
                for value in (entry_price, atr, stop_loss)
            ):
                raise ValueError(
                    f"The setup for {symbol} must contain positive finite values."
                )
            plan_values = {
                "risk_per_share": ("Risk per Share (1R)",),
                "reward_per_share": ("Reward per Share", "Reward per Share (2R)"),
                "target_price": ("Expected Target Price", "Expected Target Price (2:1)"),
                "target_move_percent": ("Target Move (%)",),
                "account_capital": ("Total Account Capital",),
                "max_account_risk": ("Max Account Risk (1%)",),
                "position_size_shares": ("Position Size (Shares)",),
                "total_capital_deployed": ("Total Capital Deployed",),
                "capital_deployed_percent": ("Capital Deployed (%)",),
                "actual_rupee_risk": ("Actual Rupee Risk",),
                "expected_profit": ("Expected Profit", "Expected Profit at 2:1"),
                "ltp": ("LTP",),
            }
            stored_plan = {}
            for key, headers_for_value in plan_values.items():
                header = next(
                    (
                        candidate
                        for candidate in headers_for_value
                        if candidate in header_indexes
                    ),
                    headers_for_value[0],
                )
                column = header_indexes.get(header)
                value = row[column] if column is not None and column < len(row) else None
                if value is None:
                    stored_plan[key] = None
                    continue
                try:
                    numeric_value = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"The saved {header} for {symbol} is not a valid number."
                    ) from exc
                if not math.isfinite(numeric_value):
                    raise ValueError(
                        f"The saved {header} for {symbol} must be finite."
                    )
                if key == "position_size_shares":
                    if numeric_value < 0 or not numeric_value.is_integer():
                        raise ValueError(
                            f"The saved position size for {symbol} must be a "
                            "non-negative whole number."
                        )
                    stored_plan[key] = int(numeric_value)
                else:
                    stored_plan[key] = numeric_value
            atr_period_value = (
                row[header_indexes["ATR Period (days)"]]
                if "ATR Period (days)" in header_indexes
                and header_indexes["ATR Period (days)"] < len(row)
                else 14
            )
            if atr_period_value is not None:
                try:
                    atr_period_days = int(atr_period_value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"The saved ATR period for {symbol} is invalid."
                    ) from exc
            else:
                atr_period_days = None
            if stored_plan["ltp"] is None:
                stored_plan["ltp"] = entry_price
            elif stored_plan["ltp"] <= 0:
                raise ValueError(f"The saved LTP for {symbol} must be positive.")
            setups.append(
                {
                    "symbol": symbol,
                    "entry_price": entry_price,
                    "atr": atr,
                    "atr_period_days": atr_period_days,
                    "stop_loss": stop_loss,
                    "updated_at": str(row[4] or ""),
                    **stored_plan,
                }
            )
        return sorted(setups, key=lambda setup: setup["symbol"])
    finally:
        workbook.close()


def save_stock_setup(
    setup: StockSetupCreate,
    masterdata_path: Path = MASTERDATA_PATH,
    *,
    settings: ApplicationSettings | None = None,
) -> dict[str, Any]:
    """Create or update a calculated trade plan in the master-data workbook."""
    symbol = setup.symbol.strip().upper()
    if not symbol:
        raise ValueError("A stock symbol is required.")
    values_to_validate = [
        (setup.entry_price, "Entry price"),
        (setup.atr, "ATR"),
        (setup.account_capital, "Total account capital"),
        (setup.ltp, "Latest market price"),
    ]
    if setup.stop_loss is not None:
        values_to_validate.append((setup.stop_loss, "Stop-loss price"))
    for value, label in values_to_validate:
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{label} must be a positive finite number.")

    settings = settings or load_application_settings()
    if setup.stop_loss is None:
        risk_per_share = settings.atr_multiplier * setup.atr
        stop_loss = setup.entry_price - risk_per_share
    else:
        stop_loss = setup.stop_loss
        risk_per_share = setup.entry_price - stop_loss
    if (
        not math.isfinite(risk_per_share)
        or risk_per_share <= 0
        or not math.isfinite(stop_loss)
        or stop_loss <= 0
    ):
        raise ValueError(
            "The stop-loss price must be positive and below the entry price."
        )
    reward_per_share = settings.risk_reward_ratio * risk_per_share
    target_price = setup.entry_price + reward_per_share
    max_account_risk = setup.account_capital * 0.01
    fractional_position_size = max_account_risk / risk_per_share
    if not all(
        math.isfinite(value)
        for value in (reward_per_share, target_price, max_account_risk, fractional_position_size)
    ):
        raise ValueError("The calculated trade plan contains a non-finite value.")
    position_size = math.floor(fractional_position_size)
    if position_size < 1:
        raise ValueError(
            "The 1% account-risk budget is too small to buy one share at the "
            "selected stop-loss distance."
        )
    capital_deployed = position_size * setup.entry_price
    target_move_percent = ((target_price - setup.ltp) / setup.ltp) * 100
    capital_deployed_percent = (
        capital_deployed / setup.account_capital
    ) * 100
    actual_rupee_risk = position_size * risk_per_share
    expected_profit = position_size * reward_per_share
    if not all(
        math.isfinite(value)
        for value in (
            reward_per_share,
            target_price,
            max_account_risk,
            capital_deployed,
            target_move_percent,
            capital_deployed_percent,
            actual_rupee_risk,
            expected_profit,
            target_move_percent,
        )
    ):
        raise ValueError("The calculated trade plan contains a non-finite value.")
    if not masterdata_path.is_file():
        raise FileNotFoundError(f"Master-data workbook not found: {masterdata_path}")

    updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    calculated_values = {
        "atr_period_days": settings.atr_period_days,
        "risk_per_share": risk_per_share,
        "reward_per_share": reward_per_share,
        "target_price": target_price,
        "target_move_percent": target_move_percent,
        "account_capital": setup.account_capital,
        "max_account_risk": max_account_risk,
        "position_size_shares": position_size,
        "total_capital_deployed": capital_deployed,
        "capital_deployed_percent": capital_deployed_percent,
        "actual_rupee_risk": actual_rupee_risk,
        "expected_profit": expected_profit,
        "ltp": setup.ltp,
    }
    setup_values = {
        "Symbol": symbol,
        "Entry Price": setup.entry_price,
        "ATR": setup.atr,
        "Stop Loss": stop_loss,
        "Updated At": updated_at,
        "ATR Period (days)": calculated_values["atr_period_days"],
        "Risk per Share (1R)": calculated_values["risk_per_share"],
        "Reward per Share": calculated_values["reward_per_share"],
        "Expected Target Price": calculated_values["target_price"],
        "Target Move (%)": calculated_values["target_move_percent"],
        "Total Account Capital": calculated_values["account_capital"],
        "Max Account Risk (1%)": calculated_values["max_account_risk"],
        "Position Size (Shares)": calculated_values["position_size_shares"],
        "Total Capital Deployed": calculated_values["total_capital_deployed"],
        "Capital Deployed (%)": calculated_values["capital_deployed_percent"],
        "Actual Rupee Risk": calculated_values["actual_rupee_risk"],
        "Expected Profit": calculated_values["expected_profit"],
        "LTP": calculated_values["ltp"],
    }
    temporary_path: Path | None = None
    try:
        with MASTERDATA_WRITE_LOCK:
            workbook = load_workbook(masterdata_path)
            try:
                if STOCK_SETUPS_SHEET_NAME in workbook.sheetnames:
                    worksheet = workbook[STOCK_SETUPS_SHEET_NAME]
                    headers = [
                        str(cell.value or "").strip() for cell in worksheet[1]
                    ]
                    if headers == STOCK_SETUP_LEGACY_HEADERS:
                        for column, header in enumerate(
                            STOCK_SETUP_HEADERS[len(STOCK_SETUP_LEGACY_HEADERS) :],
                            start=len(STOCK_SETUP_LEGACY_HEADERS) + 1,
                        ):
                            cell = worksheet.cell(1, column, value=header)
                            cell.fill = PatternFill(
                                fill_type="solid", fgColor="17243A"
                            )
                            cell.font = Font(color="FFFFFF", bold=True)
                        for row_number in range(2, worksheet.max_row + 1):
                            if worksheet.cell(row_number, 1).value:
                                worksheet.cell(row_number, 6, value=14)
                                worksheet.cell(
                                    row_number, 18,
                                    value=worksheet.cell(row_number, 2).value,
                                )
                        headers = STOCK_SETUP_HEADERS
                    elif headers in (
                        STOCK_SETUP_PREVIOUS_HEADERS,
                        STOCK_SETUP_PREVIOUS_SAVED_HEADERS,
                    ):
                        has_ltp = headers == STOCK_SETUP_PREVIOUS_SAVED_HEADERS
                        for column, header in enumerate(
                            STOCK_SETUP_HEADERS, start=1
                        ):
                            cell = worksheet.cell(1, column, value=header)
                            cell.fill = PatternFill(
                                fill_type="solid", fgColor="17243A"
                            )
                            cell.font = Font(color="FFFFFF", bold=True)
                        if not has_ltp:
                            for row_number in range(2, worksheet.max_row + 1):
                                if worksheet.cell(row_number, 1).value:
                                    worksheet.cell(
                                        row_number,
                                        18,
                                        value=worksheet.cell(row_number, 2).value,
                                    )
                        headers = STOCK_SETUP_HEADERS
                    elif headers != STOCK_SETUP_HEADERS:
                        raise ValueError(
                            f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet has "
                            "unexpected columns."
                        )
                else:
                    worksheet = workbook.create_sheet(STOCK_SETUPS_SHEET_NAME)
                    worksheet.append(STOCK_SETUP_HEADERS)
                    worksheet.freeze_panes = "A2"
                    worksheet.sheet_view.showGridLines = False
                    for cell in worksheet[1]:
                        cell.fill = PatternFill(fill_type="solid", fgColor="17243A")
                        cell.font = Font(color="FFFFFF", bold=True)
                for column, width in zip(
                    "ABCDEFGHIJKLMNOPQR", STOCK_SETUP_COLUMN_WIDTHS
                ):
                    worksheet.column_dimensions[column].width = width

                matching_rows = [
                    row_number
                    for row_number in range(2, worksheet.max_row + 1)
                    if str(worksheet.cell(row_number, 1).value or "")
                    .strip()
                    .upper()
                    == symbol
                ]
                if len(matching_rows) > 1:
                    raise ValueError(
                        f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet contains "
                        f"duplicate entries for {symbol}."
                    )
                updated = bool(matching_rows)
                row_number = matching_rows[0] if updated else worksheet.max_row + 1
                for column, header in enumerate(STOCK_SETUP_HEADERS, start=1):
                    value = setup_values[header]
                    cell = worksheet.cell(row_number, column, value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                worksheet.auto_filter.ref = f"A1:R{worksheet.max_row}"

                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent,
                    prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                workbook.save(temporary_path)
                os.replace(temporary_path, masterdata_path)
                temporary_path = None
            finally:
                workbook.close()
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()

    return {
        "symbol": symbol,
        "entry_price": setup.entry_price,
        "atr": setup.atr,
        **calculated_values,
        "stop_loss": stop_loss,
        "updated_at": updated_at,
        "updated": updated,
    }


def delete_stock_setup(
    symbol: str,
    masterdata_path: Path = MASTERDATA_PATH,
) -> bool:
    """Delete one symbol's saved setup from the master-data workbook."""
    normalized_symbol = symbol.strip().upper()
    if not normalized_symbol:
        raise ValueError("A stock symbol is required.")
    if len(normalized_symbol) > 40:
        raise ValueError("Stock symbols must be 40 characters or fewer.")
    if not masterdata_path.is_file():
        raise FileNotFoundError(f"Master-data workbook not found: {masterdata_path}")

    temporary_path: Path | None = None
    try:
        with MASTERDATA_WRITE_LOCK:
            workbook = load_workbook(masterdata_path)
            try:
                if STOCK_SETUPS_SHEET_NAME not in workbook.sheetnames:
                    return False
                worksheet = workbook[STOCK_SETUPS_SHEET_NAME]
                headers = [str(cell.value or "").strip() for cell in worksheet[1]]
                if headers not in (
                    STOCK_SETUP_LEGACY_HEADERS,
                    STOCK_SETUP_PREVIOUS_HEADERS,
                    STOCK_SETUP_PREVIOUS_SAVED_HEADERS,
                    STOCK_SETUP_HEADERS,
                ):
                    raise ValueError(
                        f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet has "
                        "unexpected columns."
                    )

                matching_rows = [
                    row_number
                    for row_number in range(2, worksheet.max_row + 1)
                    if str(worksheet.cell(row_number, 1).value or "")
                    .strip()
                    .upper()
                    == normalized_symbol
                ]
                if len(matching_rows) > 1:
                    raise ValueError(
                        f"The '{STOCK_SETUPS_SHEET_NAME}' worksheet contains "
                        f"duplicate entries for {normalized_symbol}."
                    )
                if not matching_rows:
                    return False

                worksheet.delete_rows(matching_rows[0], 1)
                last_column = (
                    "E"
                    if headers == STOCK_SETUP_LEGACY_HEADERS
                    else "Q"
                    if headers == STOCK_SETUP_PREVIOUS_HEADERS
                    else "R"
                )
                worksheet.auto_filter.ref = (
                    f"A1:{last_column}{worksheet.max_row}"
                    if worksheet.max_row > 1
                    else f"A1:{last_column}1"
                )
                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent,
                    prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                workbook.save(temporary_path)
                os.replace(temporary_path, masterdata_path)
                temporary_path = None
                return True
            finally:
                workbook.close()
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def fetch_stock_setup_market_data(
    symbol: str, *, settings: ApplicationSettings | None = None
) -> dict[str, Any]:
    """Fetch the latest NSE price, configured Wilder ATR, and short EMAs."""
    normalized_symbol = symbol.strip().upper()
    if not normalized_symbol:
        raise ValueError("A stock symbol is required.")
    if len(normalized_symbol) > 40:
        raise ValueError("Stock symbols must be 40 characters or fewer.")

    settings = settings or load_application_settings()
    atr_period = settings.atr_period_days
    ticker = yf.Ticker(f"{normalized_symbol}.NS")
    try:
        history = ticker.history(
            period="5y" if atr_period > 60 else "3mo",
            interval="1d",
            auto_adjust=False,
            actions=False,
        )
    except Exception as exc:
        raise ValueError(
            f"Could not fetch NSE price history for {normalized_symbol}: {exc}"
        ) from exc
    required_columns = {"High", "Low", "Close"}
    if history is None or history.empty or not required_columns.issubset(history.columns):
        raise ValueError(
            f"No usable NSE price history was returned for {normalized_symbol}."
        )

    history = history.dropna(subset=["High", "Low", "Close"])
    if len(history) < atr_period:
        raise ValueError(
            f"At least {atr_period} daily price bars are required to calculate ATR for "
            f"{normalized_symbol}."
        )

    true_ranges = []
    close_prices = []
    previous_close = None
    for high, low, close in history[["High", "Low", "Close"]].itertuples(
        index=False, name=None
    ):
        high, low, close = float(high), float(low), float(close)
        if not all(math.isfinite(value) for value in (high, low, close)):
            continue
        if high <= 0 or low <= 0 or close <= 0 or high < low:
            raise ValueError(
                f"Invalid daily price data was returned for {normalized_symbol}."
            )
        close_prices.append(close)
        true_range = high - low
        if previous_close is not None:
            true_range = max(
                true_range,
                abs(high - previous_close),
                abs(low - previous_close),
            )
        true_ranges.append(true_range)
        previous_close = close

    if len(true_ranges) < atr_period:
        raise ValueError(
            f"At least {atr_period} valid daily price bars are required to calculate ATR for "
            f"{normalized_symbol}."
        )
    if len(close_prices) < 20:
        raise ValueError(
            f"At least 20 valid daily price bars are required to calculate EMAs for "
            f"{normalized_symbol}."
        )
    atr = sum(true_ranges[:atr_period]) / atr_period
    for true_range in true_ranges[atr_period:]:
        atr = ((atr * (atr_period - 1)) + true_range) / atr_period

    latest_close = float(history["Close"].iloc[-1])
    price_source = "Yahoo Finance latest available price"
    try:
        quote_price = float(ticker.fast_info["last_price"])
        if not math.isfinite(quote_price) or quote_price <= 0:
            raise ValueError("The quote is not a positive finite number.")
        ltp = quote_price
    except (KeyError, TypeError, ValueError, AttributeError, YFException):
        ltp = latest_close
        price_source = "Yahoo Finance latest daily close (quote unavailable)"

    if not math.isfinite(atr) or atr <= 0:
        raise ValueError(f"Could not calculate a valid ATR for {normalized_symbol}.")
    if not math.isfinite(ltp) or ltp <= 0:
        raise ValueError(f"Could not obtain a valid latest price for {normalized_symbol}.")

    close_series = pd.Series(close_prices)
    ema_10 = float(close_series.ewm(span=10, adjust=False).mean().iloc[-1])
    ema_20 = float(close_series.ewm(span=20, adjust=False).mean().iloc[-1])
    if not all(math.isfinite(value) and value > 0 for value in (ema_10, ema_20)):
        raise ValueError(f"Could not calculate valid moving averages for {normalized_symbol}.")
    from long_indicator import ta_rsi
    rsi_14 = float(ta_rsi(close_series, 14).iloc[-1])

    latest_bar = history.index[-1]
    return {
        "symbol": normalized_symbol,
        "ltp": ltp,
        "atr": atr,
        "ema_10": ema_10,
        "ema_20": ema_20,
        "rsi_14": round(rsi_14, 2) if math.isfinite(rsi_14) else None,
        "atr_period_days": atr_period,
        "price_source": price_source,
        "price_as_of": str(latest_bar.date()),
    }


def _set_symbol_sheet_value(
    workbook: Any,
    symbol: str,
    sheet_name: str,
    value_header: str,
    value: Any | None,
) -> tuple[bool, bool]:
    """Update one symbol worksheet and report whether it changed or was removed."""
    if sheet_name in workbook.sheetnames:
        worksheet = workbook[sheet_name]
    elif value is None:
        return False, False
    else:
        worksheet = workbook.create_sheet(sheet_name)
        worksheet.append(["Symbol", value_header])
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = "A1:B1"
        worksheet.column_dimensions["A"].width = 20
        worksheet.column_dimensions["B"].width = (
            80 if value_header == "Note" else 14
        )

    headers = {
        str(cell.value).strip().casefold(): cell.column
        for cell in worksheet[1]
        if cell.value is not None
    }
    value_key = value_header.casefold()
    if "symbol" not in headers or value_key not in headers:
        raise ValueError(
            f"The '{sheet_name}' worksheet must have Symbol and "
            f"{value_header} columns."
        )

    symbol_column = headers["symbol"]
    value_column = headers[value_key]
    matching_rows = [
        row_number
        for row_number in range(2, worksheet.max_row + 1)
        if str(worksheet.cell(row_number, symbol_column).value or "")
        .strip()
        .upper()
        == symbol
    ]
    if len(matching_rows) > 1:
        raise ValueError(
            f"The '{sheet_name}' worksheet contains duplicate entries for {symbol}."
        )

    if value is None:
        if matching_rows:
            worksheet.delete_rows(matching_rows[0], 1)
            return True, True
        return False, False

    if matching_rows:
        value_cell = worksheet.cell(matching_rows[0], value_column)
        changed = value_cell.value != value
        value_cell.value = value
    else:
        worksheet.append([symbol, value])
        value_cell = worksheet.cell(worksheet.max_row, value_column)
        changed = True
    if isinstance(value, str):
        value_cell.data_type = "s"
    return changed, False


def _save_symbol_sheet_value(
    symbol: str,
    sheet_name: str,
    value_header: str,
    value: Any | None,
    masterdata_path: Path,
    remove_from: tuple[str, str] | None = None,
) -> bool:
    """Upsert a symbol value or remove its worksheet row when value is None."""
    normalized_symbol = symbol.strip().upper()
    if not normalized_symbol:
        raise ValueError("A stock symbol is required.")
    if not masterdata_path.is_file():
        raise FileNotFoundError(f"Master-data workbook not found: {masterdata_path}")

    with MASTERDATA_WRITE_LOCK:
        workbook = load_workbook(masterdata_path)
        try:
            needs_save, removed = _set_symbol_sheet_value(
                workbook,
                normalized_symbol,
                sheet_name,
                value_header,
                value,
            )
            if value is not None and remove_from:
                other_changed, _ = _set_symbol_sheet_value(
                    workbook,
                    normalized_symbol,
                    remove_from[0],
                    remove_from[1],
                    None,
                )
                needs_save = needs_save or other_changed

            if needs_save:
                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent,
                    prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                try:
                    workbook.save(temporary_path)
                    os.replace(temporary_path, masterdata_path)
                finally:
                    if temporary_path.exists():
                        temporary_path.unlink()
            return removed
        finally:
            workbook.close()


def save_stock_note(
    symbol: str, note: str, masterdata_path: Path = MASTERDATA_PATH
) -> bool:
    """Upsert a note; an empty note removes its row from the notes worksheet."""
    normalized_note = note.strip()
    return _save_symbol_sheet_value(
        symbol,
        NOTES_SHEET_NAME,
        "Note",
        normalized_note or None,
        masterdata_path,
    )


def save_stock_ignore(
    symbol: str, ignored: bool, masterdata_path: Path = MASTERDATA_PATH
) -> bool:
    """Store an ignored symbol, clearing invest status when enabling it."""
    return _save_symbol_sheet_value(
        symbol,
        IGNORED_SHEET_NAME,
        "Ignored",
        True if ignored else None,
        masterdata_path,
        remove_from=(INVESTED_SHEET_NAME, "Invested"),
    )


def save_stock_investment(
    symbol: str, invested: bool, masterdata_path: Path = MASTERDATA_PATH
) -> bool:
    """Store an invested symbol, clearing ignore status when enabling it."""
    return _save_symbol_sheet_value(
        symbol,
        INVESTED_SHEET_NAME,
        "Invested",
        True if invested else None,
        masterdata_path,
        remove_from=(IGNORED_SHEET_NAME, "Ignored"),
    )


def _combine_legacy_trade_notes(trade_thesis: Any, market_conditions: Any) -> str:
    """Keep both legacy entry notes together when moving to the single Notes field."""
    notes = []
    if trade_thesis:
        notes.append(f"Trade thesis:\n{trade_thesis}")
    if market_conditions:
        notes.append(f"Market conditions:\n{market_conditions}")
    return "\n\n".join(notes)


def _ensure_tradebook_sheet(workbook: Any) -> Any:
    """Create the tradebook worksheet and return it, preserving other sheets."""
    if TRADEBOOK_SHEET_NAME in workbook.sheetnames:
        worksheet = workbook[TRADEBOOK_SHEET_NAME]
        existing_headers = [
            str(cell.value or "").strip() for cell in worksheet[1]
        ]
        if existing_headers == TRADEBOOK_LEGACY_HEADERS:
            for row_number in range(2, worksheet.max_row + 1):
                notes = _combine_legacy_trade_notes(
                    worksheet.cell(row_number, 20).value,
                    worksheet.cell(row_number, 21).value,
                )
                notes_cell = worksheet.cell(row_number, 20, value=notes)
                notes_cell.data_type = "s"
            worksheet.cell(row=1, column=20, value="Notes")
            worksheet.delete_cols(21, 1)
            existing_headers = TRADEBOOK_HEADERS.copy()
        if existing_headers in (
            TRADEBOOK_BASE_HEADERS,
            TRADEBOOK_TARGET_HEADERS,
            TRADEBOOK_CORE_HEADERS,
            TRADEBOOK_HEADERS,
        ):
            target_needs_migration = existing_headers == TRADEBOOK_BASE_HEADERS
            for column, header in enumerate(
                TRADEBOOK_HEADERS[len(existing_headers) :],
                start=len(existing_headers) + 1,
            ):
                header_cell = worksheet.cell(row=1, column=column, value=header)
                header_cell.fill = PatternFill(fill_type="solid", fgColor="17243A")
                header_cell.font = Font(color="FFFFFF", bold=True)
            for column, width in {
                "L": 14,
                "M": 16,
                "N": 12,
                "O": 14,
                "P": 15,
                "Q": 17,
                "R": 13,
                "S": 28,
                "T": 60,
            }.items():
                worksheet.column_dimensions[column].width = width
            headers = {
                str(cell.value).strip().casefold(): cell.column
                for cell in worksheet[1]
                if cell.value is not None
            }
            if target_needs_migration:
                target_column = headers["target price"]
                for row_number in range(2, worksheet.max_row + 1):
                    buy_price = worksheet.cell(
                        row_number, headers["buy price"]
                    ).value
                    stop_loss = worksheet.cell(
                        row_number, headers["stop loss"]
                    ).value
                    ratio = worksheet.cell(
                        row_number, headers["r:r (reward multiple)"]
                    ).value
                    try:
                        buy_price = float(buy_price)
                        stop_loss = float(stop_loss)
                        ratio = float(ratio)
                    except (TypeError, ValueError):
                        continue
                    if (
                        math.isfinite(buy_price)
                        and math.isfinite(stop_loss)
                        and math.isfinite(ratio)
                        and 0 < stop_loss < buy_price
                        and ratio > 0
                    ):
                        worksheet.cell(
                            row_number,
                            target_column,
                            value=buy_price + ratio * (buy_price - stop_loss),
                        )
            worksheet.auto_filter.ref = (
                f"A1:{chr(64 + len(TRADEBOOK_HEADERS))}{worksheet.max_row}"
            )
        elif existing_headers != TRADEBOOK_HEADERS:
            raise ValueError(
                f"The '{TRADEBOOK_SHEET_NAME}' worksheet has unexpected columns."
            )
        return worksheet

    worksheet = workbook.create_sheet(TRADEBOOK_SHEET_NAME)
    worksheet.append(TRADEBOOK_HEADERS)
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = f"A1:{chr(64 + len(TRADEBOOK_HEADERS))}1"
    worksheet.sheet_view.showGridLines = False
    for cell in worksheet[1]:
        cell.fill = PatternFill(fill_type="solid", fgColor="17243A")
        cell.font = Font(color="FFFFFF", bold=True)
    for column, width in {
        "A": 18,
        "B": 16,
        "C": 14,
        "D": 24,
        "E": 24,
        "F": 14,
        "G": 22,
        "H": 20,
        "I": 15,
        "J": 44,
        "K": 26,
        "L": 14,
        "M": 16,
        "N": 12,
        "O": 14,
        "P": 15,
        "Q": 17,
        "R": 13,
        "S": 28,
        "T": 60,
    }.items():
        worksheet.column_dimensions[column].width = width
    return worksheet


def _ensure_tradebook_exits_sheet(workbook: Any) -> Any:
    """Create the exit ledger and migrate any legacy single-exit records."""
    if TRADEBOOK_EXITS_SHEET_NAME in workbook.sheetnames:
        worksheet = workbook[TRADEBOOK_EXITS_SHEET_NAME]
        existing_headers = [
            str(cell.value or "").strip() for cell in worksheet[1]
        ]
        if existing_headers != TRADEBOOK_EXITS_HEADERS:
            raise ValueError(
                f"The '{TRADEBOOK_EXITS_SHEET_NAME}' worksheet has unexpected columns."
            )
        return worksheet

    worksheet = workbook.create_sheet(TRADEBOOK_EXITS_SHEET_NAME)
    worksheet.append(TRADEBOOK_EXITS_HEADERS)
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = "A1:J1"
    worksheet.sheet_view.showGridLines = False
    for cell in worksheet[1]:
        cell.fill = PatternFill(fill_type="solid", fgColor="17243A")
        cell.font = Font(color="FFFFFF", bold=True)
    for column, width in {
        "A": 22,
        "B": 36,
        "C": 15,
        "D": 16,
        "E": 15,
        "F": 17,
        "G": 13,
        "H": 26,
        "I": 60,
        "J": 26,
    }.items():
        worksheet.column_dimensions[column].width = width

    tradebook = _ensure_tradebook_sheet(workbook)
    trade_headers = {
        str(cell.value).strip().casefold(): cell.column
        for cell in tradebook[1]
        if cell.value is not None
    }
    for row_number in range(2, tradebook.max_row + 1):
        trade_id = tradebook.cell(row_number, trade_headers["trade id"]).value
        actual_buy_price = tradebook.cell(
            row_number, trade_headers["actual buy price"]
        ).value
        position_quantity = tradebook.cell(
            row_number, trade_headers["quantity"]
        ).value
        exit_price = tradebook.cell(row_number, trade_headers["exit price"]).value
        exit_date = tradebook.cell(row_number, trade_headers["exit date"]).value
        if not all(
            value is not None
            for value in (trade_id, actual_buy_price, position_quantity, exit_price, exit_date)
        ):
            continue
        position_quantity = int(position_quantity)
        if position_quantity <= 0:
            raise ValueError(
                f"Trade '{trade_id}' has an invalid legacy exit quantity."
            )
        realized_pnl = tradebook.cell(
            row_number, trade_headers["realized p&l"]
        ).value
        if realized_pnl is None:
            realized_pnl = (
                float(exit_price) - float(actual_buy_price)
            ) * position_quantity
        return_percent = tradebook.cell(
            row_number, trade_headers["return (%)"]
        ).value
        if return_percent is None:
            return_percent = (
                float(realized_pnl)
                / (float(actual_buy_price) * position_quantity)
                * 100
            )
        worksheet.append(
            [
                f"legacy-{trade_id}",
                str(trade_id),
                str(exit_date),
                position_quantity,
                float(exit_price),
                float(realized_pnl),
                float(return_percent),
                str(
                    tradebook.cell(row_number, trade_headers["plan result"]).value
                    or ""
                ),
                "",
                str(
                    tradebook.cell(row_number, trade_headers["created at"]).value
                    or ""
                ),
            ]
        )
    worksheet.auto_filter.ref = f"A1:J{worksheet.max_row}"
    return worksheet


def load_tradebook(masterdata_path: Path = MASTERDATA_PATH) -> list[dict[str, Any]]:
    """Load saved trade records from the optional Tradebook worksheet."""
    workbook = load_workbook(masterdata_path, read_only=True, data_only=True)
    try:
        if TRADEBOOK_SHEET_NAME not in workbook.sheetnames:
            return []
        worksheet = workbook[TRADEBOOK_SHEET_NAME]
        headers = {
            str(cell.value).strip().casefold(): cell.column
            for cell in worksheet[1]
            if cell.value is not None
        }
        expected = {
            "trade id",
            "symbol",
            "buy price",
            "sector",
            "industry",
            "stop loss",
            "r:r (reward multiple)",
            "investment amount",
            "buy date",
            "screenshot",
            "created at",
        }
        if not expected.issubset(headers):
            raise ValueError(
                f"The '{TRADEBOOK_SHEET_NAME}' worksheet is missing required columns."
            )

        trade_rows = list(worksheet.iter_rows(min_row=2, values_only=True))

        def optional_number(row: Any, row_headers: dict[str, int], name: str) -> float | None:
            if name not in row_headers or row[row_headers[name] - 1] is None:
                return None
            return float(row[row_headers[name] - 1])

        def optional_text(row: Any, row_headers: dict[str, int], name: str) -> str:
            if name not in row_headers:
                return ""
            return str(row[row_headers[name] - 1] or "")

        exits_by_trade: dict[str, list[dict[str, Any]]] = {}
        if TRADEBOOK_EXITS_SHEET_NAME in workbook.sheetnames:
            exits_worksheet = workbook[TRADEBOOK_EXITS_SHEET_NAME]
            exit_headers = {
                str(cell.value).strip().casefold(): cell.column
                for cell in exits_worksheet[1]
                if cell.value is not None
            }
            if not set(TRADEBOOK_EXITS_HEADERS).issubset(
                {str(cell.value) for cell in exits_worksheet[1] if cell.value is not None}
            ):
                raise ValueError(
                    f"The '{TRADEBOOK_EXITS_SHEET_NAME}' worksheet is missing required columns."
                )
            for row in exits_worksheet.iter_rows(min_row=2, values_only=True):
                trade_id = optional_text(row, exit_headers, "trade id")
                if not trade_id:
                    continue
                exit_entry = {
                    "exit_id": optional_text(row, exit_headers, "exit id"),
                    "exit_date": optional_text(row, exit_headers, "exit date"),
                    "quantity": int(
                        optional_number(row, exit_headers, "exit quantity") or 0
                    ),
                    "exit_price": optional_number(row, exit_headers, "exit price") or 0,
                    "realized_pnl": optional_number(
                        row, exit_headers, "realized p&l"
                    ) or 0,
                    "return_percent": optional_number(
                        row, exit_headers, "return (%)"
                    ),
                    "plan_result": optional_text(row, exit_headers, "plan result"),
                    "notes": optional_text(row, exit_headers, "notes"),
                    "created_at": optional_text(row, exit_headers, "created at"),
                }
                exits_by_trade.setdefault(trade_id, []).append(exit_entry)

        trades = []
        for row in trade_rows:
            trade_id_value = row[headers["trade id"] - 1]
            if trade_id_value is None:
                continue
            trade_id = str(trade_id_value)

            actual_buy_price = optional_number(row, headers, "actual buy price")
            quantity_value = optional_number(row, headers, "quantity")
            quantity = int(quantity_value) if quantity_value is not None else None
            exits = exits_by_trade.get(trade_id, [])
            if (
                TRADEBOOK_EXITS_SHEET_NAME not in workbook.sheetnames
                and actual_buy_price is not None
                and quantity is not None
                and optional_number(row, headers, "exit price") is not None
            ):
                legacy_exit_price = optional_number(row, headers, "exit price") or 0
                legacy_exit_quantity = quantity
                legacy_pnl = optional_number(row, headers, "realized p&l")
                if legacy_pnl is None:
                    legacy_pnl = (
                        legacy_exit_price - actual_buy_price
                    ) * legacy_exit_quantity
                legacy_return = optional_number(row, headers, "return (%)")
                if legacy_return is None and actual_buy_price * quantity:
                    legacy_return = legacy_pnl / (actual_buy_price * quantity) * 100
                exits = [
                    {
                        "exit_id": f"legacy-{trade_id}",
                        "exit_date": optional_text(row, headers, "exit date"),
                        "quantity": legacy_exit_quantity,
                        "exit_price": legacy_exit_price,
                        "realized_pnl": legacy_pnl,
                        "return_percent": legacy_return,
                        "plan_result": optional_text(row, headers, "plan result"),
                        "notes": "",
                        "created_at": optional_text(row, headers, "created at"),
                    }
                ]

            exits.sort(
                key=lambda entry: (
                    entry["exit_date"],
                    entry["created_at"],
                    entry["exit_id"],
                )
            )
            exited_quantity = sum(entry["quantity"] for entry in exits)
            remaining_quantity = (
                quantity - exited_quantity if quantity is not None else None
            )
            if remaining_quantity is not None and remaining_quantity < 0:
                raise ValueError(
                    f"Trade '{trade_id}' has exits greater than its bought quantity."
                )
            total_exit_value = sum(
                entry["exit_price"] * entry["quantity"] for entry in exits
            )
            average_exit_price = (
                total_exit_value / exited_quantity if exited_quantity else None
            )
            realized_pnl = (
                sum(entry["realized_pnl"] for entry in exits)
                if exits
                else optional_number(row, headers, "realized p&l")
            )
            total_cost = (
                actual_buy_price * quantity
                if actual_buy_price is not None and quantity is not None
                else None
            )
            return_percent = (
                realized_pnl / total_cost * 100
                if realized_pnl is not None and total_cost
                else optional_number(row, headers, "return (%)")
            )
            plan_results = {
                entry["plan_result"] for entry in exits if entry["plan_result"]
            }
            if exits and remaining_quantity and remaining_quantity > 0:
                plan_result = "Partially exited"
            elif len(plan_results) > 1:
                plan_result = "Mixed vs plan"
            elif plan_results:
                plan_result = next(iter(plan_results))
            else:
                plan_result = optional_text(row, headers, "plan result")

            notes = optional_text(row, headers, "notes")
            if "notes" not in headers:
                notes = _combine_legacy_trade_notes(
                    optional_text(row, headers, "trade thesis"),
                    optional_text(row, headers, "market conditions"),
                )

            trades.append(
                {
                    "trade_id": trade_id,
                    "symbol": optional_text(row, headers, "symbol"),
                    "buy_price": float(row[headers["buy price"] - 1]),
                    "sector": optional_text(row, headers, "sector"),
                    "industry": optional_text(row, headers, "industry"),
                    "stop_loss": float(row[headers["stop loss"] - 1]),
                    "risk_reward_ratio": float(
                        row[headers["r:r (reward multiple)"] - 1]
                    ),
                    "target_price": optional_number(row, headers, "target price"),
                    "investment_amount": float(
                        row[headers["investment amount"] - 1]
                    ),
                    "buy_date": str(row[headers["buy date"] - 1]),
                    "screenshot": optional_text(row, headers, "screenshot"),
                    "created_at": optional_text(row, headers, "created at"),
                    "actual_buy_price": actual_buy_price,
                    "quantity": quantity,
                    "exited_quantity": exited_quantity,
                    "remaining_quantity": remaining_quantity,
                    "exit_price": average_exit_price,
                    "exit_date": exits[-1]["exit_date"] if exits else None,
                    "realized_pnl": realized_pnl,
                    "return_percent": return_percent,
                    "plan_result": plan_result,
                    "is_closed": (
                        quantity is not None
                        and remaining_quantity == 0
                    ),
                    "exits": exits,
                    "notes": notes,
                }
            )
        return trades
    finally:
        workbook.close()


def _decode_trade_screenshot(encoded: str) -> tuple[bytes, str]:
    try:
        image_bytes = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise TradeRecordValidationError(
            "The uploaded screenshot is not valid base64 data."
        ) from exc
    if not image_bytes or len(image_bytes) > MAX_TRADEBOOK_IMAGE_BYTES:
        raise TradeRecordValidationError("The screenshot must be no larger than 8 MB.")
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return image_bytes, ".png"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return image_bytes, ".jpg"
    if image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        return image_bytes, ".webp"
    raise TradeRecordValidationError("Upload a PNG, JPEG, or WebP screenshot.")


def save_trade_record(
    trade: TradeRecordCreate,
    masterdata_path: Path | None = None,
    images_path: Path | None = None,
    *,
    trade_id: str | None = None,
    filled_quantity: int | None = None,
) -> dict[str, Any]:
    """Validate and save one planned trade and its screenshot."""
    masterdata_path = masterdata_path or MASTERDATA_PATH
    images_path = images_path or TRADEBOOK_IMAGES_PATH
    symbol = trade.symbol.strip().upper()
    if not symbol or len(symbol) > 40:
        raise TradeRecordValidationError("Enter a valid stock symbol.")
    if not trade.sector.strip() or not trade.industry.strip():
        raise TradeRecordValidationError("Sector and industry are required.")
    for value, label in (
        (trade.buy_price, "Buy price"),
        (trade.target_price, "Target price"),
        (trade.stop_loss, "Stop loss"),
        (trade.investment_amount, "Investment amount"),
    ):
        if not math.isfinite(value) or value <= 0:
            raise TradeRecordValidationError(
                f"{label} must be a positive finite number."
            )
    if not trade.stop_loss < trade.buy_price < trade.target_price:
        raise TradeRecordValidationError(
            "For a long trade, stop loss must be below buy price and target above it."
        )
    risk_reward_ratio = (trade.target_price - trade.buy_price) / (
        trade.buy_price - trade.stop_loss
    )
    if not math.isfinite(risk_reward_ratio) or risk_reward_ratio <= 0:
        raise TradeRecordValidationError("Risk/reward ratio could not be calculated.")

    if filled_quantity is not None and (
        isinstance(filled_quantity, bool) or not isinstance(filled_quantity, int)
        or filled_quantity <= 0 or trade_id is None or trade.screenshot_base64
    ):
        raise TradeRecordValidationError("Invalid confirmed fill details.")
    trade_id = trade_id or uuid.uuid4().hex
    image_bytes, image_extension = (
        _decode_trade_screenshot(trade.screenshot_base64)
        if trade.screenshot_base64 else (b"", "")
    )
    image_filename = f"{trade_id}{image_extension}" if image_bytes else ""
    image_path = images_path / image_filename if image_filename else None
    temp_path: Path | None = None
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        with MASTERDATA_WRITE_LOCK:
            if image_path is not None:
                images_path.mkdir(parents=True, exist_ok=True)
                image_path.write_bytes(image_bytes)
            workbook = load_workbook(masterdata_path)
            try:
                worksheet = _ensure_tradebook_sheet(workbook)
                if filled_quantity is not None:
                    for row in worksheet.iter_rows(min_row=2, values_only=True):
                        if row[0] == trade_id:
                            if row[1] != symbol or row[12] != trade.buy_price or row[13] != filled_quantity:
                                raise TradeRecordValidationError(
                                    "Existing broker trade does not match the confirmed fill."
                                )
                            return {"trade_id": trade_id, "symbol": symbol}
                worksheet.insert_rows(2)
                values = [
                    trade_id,
                    symbol,
                    trade.buy_price,
                    trade.sector.strip(),
                    trade.industry.strip(),
                    trade.stop_loss,
                    risk_reward_ratio,
                    trade.investment_amount,
                    trade.buy_date.isoformat(),
                    image_filename,
                    created_at,
                    trade.target_price,
                    trade.buy_price if filled_quantity is not None else None,
                    filled_quantity,
                    None,
                    None,
                    None,
                    None,
                    None,
                    trade.notes.strip(),
                ]
                for column, value in enumerate(values, start=1):
                    cell = worksheet.cell(row=2, column=column, value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                if image_filename:
                    worksheet.cell(row=2, column=10).hyperlink = (
                        f"../tradebook_images/{image_filename}"
                    )
                worksheet.auto_filter.ref = (
                    f"A1:{chr(64 + len(TRADEBOOK_HEADERS))}{worksheet.max_row}"
                )
                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent,
                    prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx",
                    delete=False,
                ) as temporary_file:
                    temp_path = Path(temporary_file.name)
                workbook.save(temp_path)
            finally:
                workbook.close()
            os.replace(temp_path, masterdata_path)
            temp_path = None
    except Exception:
        if image_path is not None and image_path.exists():
            image_path.unlink()
        raise
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()

    return {
        "trade_id": trade_id,
        "symbol": symbol,
        "buy_price": trade.buy_price,
        "sector": trade.sector.strip(),
        "industry": trade.industry.strip(),
        "stop_loss": trade.stop_loss,
        "risk_reward_ratio": risk_reward_ratio,
        "target_price": trade.target_price,
        "investment_amount": trade.investment_amount,
        "buy_date": trade.buy_date.isoformat(),
        "notes": trade.notes.strip(),
        "screenshot": image_filename,
        "created_at": created_at,
    }


def add_trade_screenshot(
    trade_id: str,
    encoded: str,
    masterdata_path: Path | None = None,
    images_path: Path | None = None,
) -> str:
    """Attach a screenshot to an existing trade that does not already have one."""
    image_bytes, extension = _decode_trade_screenshot(encoded)
    masterdata_path = masterdata_path or MASTERDATA_PATH
    images_path = images_path or TRADEBOOK_IMAGES_PATH
    image_filename = f"{uuid.uuid4().hex}{extension}"
    image_path = images_path / image_filename
    temp_path: Path | None = None
    created = False
    try:
        with MASTERDATA_WRITE_LOCK:
            workbook = load_workbook(masterdata_path)
            try:
                worksheet = _ensure_tradebook_sheet(workbook)
                headers = {
                    str(cell.value).strip().casefold(): cell.column
                    for cell in worksheet[1] if cell.value is not None
                }
                row = next(
                    (row for row in range(2, worksheet.max_row + 1)
                     if str(worksheet.cell(row, headers["trade id"]).value) == trade_id),
                    None,
                )
                if row is None:
                    raise TradeRecordNotFoundError("Tradebook record not found.")
                cell = worksheet.cell(row, headers["screenshot"])
                if cell.value:
                    raise TradeScreenshotExistsError("This trade already has a screenshot.")
                images_path.mkdir(parents=True, exist_ok=True)
                with image_path.open("xb") as image_file:
                    created = True
                    image_file.write(image_bytes)
                cell.value = image_filename
                cell.hyperlink = f"../tradebook_images/{image_filename}"
                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent, prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx", delete=False,
                ) as temporary_file:
                    temp_path = Path(temporary_file.name)
                workbook.save(temp_path)
            finally:
                workbook.close()
            os.replace(temp_path, masterdata_path)
            temp_path = None
            created = False
    finally:
        if created:
            image_path.unlink(missing_ok=True)
        if temp_path:
            temp_path.unlink(missing_ok=True)
    return image_filename


def record_trade_exit(
    trade_id: str,
    exit_record: TradeExitCreate,
    masterdata_path: Path | None = None,
) -> dict[str, Any]:
    """Record one exit fill and update the position's cumulative outcome."""
    masterdata_path = masterdata_path or MASTERDATA_PATH
    for value, label in ((exit_record.exit_price, "Exit price"),):
        if not math.isfinite(value) or value <= 0:
            raise TradeRecordValidationError(
                f"{label} must be a positive finite number."
            )

    temporary_path: Path | None = None
    try:
        with MASTERDATA_WRITE_LOCK:
            workbook = load_workbook(masterdata_path)
            try:
                worksheet = _ensure_tradebook_sheet(workbook)
                exits_worksheet = _ensure_tradebook_exits_sheet(workbook)
                headers = {
                    str(cell.value).strip().casefold(): cell.column
                    for cell in worksheet[1]
                    if cell.value is not None
                }
                matching_rows = [
                    row_number
                    for row_number in range(2, worksheet.max_row + 1)
                    if str(
                        worksheet.cell(row_number, headers["trade id"]).value or ""
                    )
                    == trade_id
                ]
                if not matching_rows:
                    raise TradeRecordNotFoundError("Trade record not found.")
                if len(matching_rows) > 1:
                    raise ValueError(f"Duplicate trade ID: {trade_id}")
                row_number = matching_rows[0]
                stored_buy_price = worksheet.cell(
                    row_number, headers["actual buy price"]
                ).value
                stored_quantity = worksheet.cell(
                    row_number, headers["quantity"]
                ).value
                if stored_buy_price is None and stored_quantity is None:
                    if (
                        exit_record.actual_buy_price is None
                        or exit_record.position_quantity is None
                    ):
                        raise TradeRecordValidationError(
                            "Enter the actual average buy price and total shares on the first exit."
                        )
                    actual_buy_price = exit_record.actual_buy_price
                    position_quantity = exit_record.position_quantity
                elif stored_buy_price is not None and stored_quantity is not None:
                    if (
                        exit_record.actual_buy_price is not None
                        or exit_record.position_quantity is not None
                    ):
                        raise TradeRecordValidationError(
                            "Actual buy price and total shares are already recorded for this trade."
                        )
                    actual_buy_price = float(stored_buy_price)
                    position_quantity = int(stored_quantity)
                else:
                    raise ValueError(
                        f"Trade '{trade_id}' has incomplete position details."
                    )

                if not math.isfinite(actual_buy_price) or actual_buy_price <= 0:
                    raise TradeRecordValidationError(
                        "Actual buy price must be a positive finite number."
                    )
                if position_quantity <= 0 or exit_record.exit_quantity <= 0:
                    raise TradeRecordValidationError(
                        "Share quantities must be positive whole numbers."
                    )

                exits_headers = {
                    str(cell.value).strip().casefold(): cell.column
                    for cell in exits_worksheet[1]
                    if cell.value is not None
                }
                previous_exits = []
                for exit_row in exits_worksheet.iter_rows(
                    min_row=2, values_only=True
                ):
                    if str(
                        exit_row[exits_headers["trade id"] - 1] or ""
                    ) == trade_id:
                        previous_exits.append(
                            {
                                "quantity": int(
                                    exit_row[exits_headers["exit quantity"] - 1]
                                ),
                                "exit_price": float(
                                    exit_row[exits_headers["exit price"] - 1]
                                ),
                                "realized_pnl": float(
                                    exit_row[exits_headers["realized p&l"] - 1]
                                ),
                                "plan_result": str(
                                    exit_row[exits_headers["plan result"] - 1] or ""
                                ),
                                "exit_date": str(
                                    exit_row[exits_headers["exit date"] - 1] or ""
                                ),
                            }
                        )
                exited_quantity = sum(
                    previous_exit["quantity"] for previous_exit in previous_exits
                )
                remaining_quantity = position_quantity - exited_quantity
                if remaining_quantity <= 0:
                    raise TradeRecordAlreadyClosedError(
                        "This trade has no shares remaining to exit."
                    )
                if exit_record.exit_quantity > remaining_quantity:
                    raise TradeRecordValidationError(
                        f"Cannot exit {exit_record.exit_quantity} shares; "
                        f"only {remaining_quantity} remain."
                    )

                target_price = float(
                    worksheet.cell(row_number, headers["target price"]).value
                )
                stop_loss = float(
                    worksheet.cell(row_number, headers["stop loss"]).value
                )
                if exit_record.exit_price >= target_price:
                    plan_result = "At or above target"
                elif exit_record.exit_price <= stop_loss:
                    plan_result = "At or below stop"
                else:
                    plan_result = "Between stop and target"

                cost_basis = actual_buy_price * exit_record.exit_quantity
                realized_pnl = (
                    exit_record.exit_price - actual_buy_price
                ) * exit_record.exit_quantity
                exit_return_percent = realized_pnl / cost_basis * 100
                if not all(
                    math.isfinite(value)
                    for value in (cost_basis, realized_pnl, exit_return_percent)
                ):
                    raise TradeRecordValidationError(
                        "The realized result is outside the supported range."
                    )
                created_at = datetime.now().astimezone().isoformat(timespec="seconds")
                exit_id = uuid.uuid4().hex
                exits_worksheet.append(
                    [
                        exit_id,
                        trade_id,
                        exit_record.exit_date.isoformat(),
                        exit_record.exit_quantity,
                        exit_record.exit_price,
                        realized_pnl,
                        exit_return_percent,
                        plan_result,
                        exit_record.notes.strip(),
                        created_at,
                    ]
                )
                for cell in exits_worksheet[exits_worksheet.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
                exits_worksheet.auto_filter.ref = (
                    f"A1:J{exits_worksheet.max_row}"
                )

                all_exits = previous_exits + [
                    {
                        "quantity": exit_record.exit_quantity,
                        "exit_price": exit_record.exit_price,
                        "realized_pnl": realized_pnl,
                        "plan_result": plan_result,
                        "exit_date": exit_record.exit_date.isoformat(),
                    }
                ]
                exited_quantity += exit_record.exit_quantity
                remaining_quantity = position_quantity - exited_quantity
                cumulative_pnl = sum(
                    entry["realized_pnl"] for entry in all_exits
                )
                average_exit_price = sum(
                    entry["exit_price"] * entry["quantity"] for entry in all_exits
                ) / exited_quantity
                total_return_percent = (
                    cumulative_pnl / (actual_buy_price * position_quantity) * 100
                )
                plan_results = {
                    entry["plan_result"]
                    for entry in all_exits
                    if entry["plan_result"]
                }
                if remaining_quantity:
                    summary_result = "Partially exited"
                elif len(plan_results) > 1:
                    summary_result = "Mixed vs plan"
                else:
                    summary_result = next(iter(plan_results), "")
                latest_exit_date = max(
                    entry["exit_date"] for entry in all_exits
                )
                values = {
                    "actual buy price": actual_buy_price,
                    "quantity": position_quantity,
                    "exit price": average_exit_price,
                    "exit date": latest_exit_date,
                    "realized p&l": cumulative_pnl,
                    "return (%)": total_return_percent,
                    "plan result": summary_result,
                }
                for header, value in values.items():
                    cell = worksheet.cell(row_number, headers[header], value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"

                with tempfile.NamedTemporaryFile(
                    dir=masterdata_path.parent,
                    prefix=f".{masterdata_path.stem}-",
                    suffix=".xlsx",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                workbook.save(temporary_path)
            finally:
                workbook.close()
            os.replace(temporary_path, masterdata_path)
            temporary_path = None
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()

    return {
        "trade_id": trade_id,
        "exit_id": exit_id,
        "actual_buy_price": actual_buy_price,
        "quantity": exit_record.exit_quantity,
        "position_quantity": position_quantity,
        "remaining_quantity": remaining_quantity,
        "exit_price": exit_record.exit_price,
        "exit_date": exit_record.exit_date.isoformat(),
        "realized_pnl": realized_pnl,
        "cumulative_realized_pnl": cumulative_pnl,
        "return_percent": total_return_percent,
        "plan_result": plan_result,
        "is_closed": remaining_quantity == 0,
        "notes": exit_record.notes.strip(),
    }


def _normalize_market_caps(data: pd.DataFrame) -> pd.Series:
    """Map CSV cap labels to consistent display labels."""
    if "Marketcapname" not in data.columns:
        return pd.Series("", index=data.index, dtype="string")
    normalized = data["Marketcapname"].astype("string").str.strip().str.casefold()
    return normalized.map(MARKET_CAP_LABELS).fillna("")


def _load_backtest_data(csv_path: Path) -> pd.DataFrame:
    """Load and normalize scan rows used by the sector dashboard."""
    data = pd.read_csv(csv_path, encoding="utf-8-sig")
    missing_columns = sorted(REQUIRED_COLUMNS.difference(data.columns))
    if missing_columns:
        raise ValueError(
            "The backtest CSV is missing required columns: "
            + ", ".join(missing_columns)
        )
    if data.empty:
        raise ValueError("The backtest CSV contains no stock rows.")

    parsed_dates = pd.to_datetime(
        data["Date"], format="%d-%m-%Y %I:%M %p", errors="coerce"
    )
    invalid_date_count = int(parsed_dates.isna().sum())
    if invalid_date_count:
        raise ValueError(
            f"The backtest CSV contains {invalid_date_count} invalid date value(s)."
        )

    normalized_symbols = data["Symbol"].astype("string").str.strip().str.upper()
    normalized_sectors = data["Sector"].astype("string").str.strip()
    normalized_sectors = normalized_sectors.mask(normalized_sectors.eq(""))
    data = data.assign(
        _date=parsed_dates,
        _month=parsed_dates.dt.to_period("M"),
        _week=parsed_dates.dt.to_period("W-SUN"),
        Symbol=normalized_symbols,
        Sector=normalized_sectors,
        MarketCap=_normalize_market_caps(data),
    )
    invalid_symbol_rows = data["Symbol"].isna() | data["Symbol"].eq("")
    invalid_symbol_count = int(invalid_symbol_rows.sum())
    if invalid_symbol_count:
        raise ValueError(
            f"The backtest CSV contains {invalid_symbol_count} row(s) without a symbol."
        )
    return data


def load_latest_stock_classifications(
    invested_symbols: set[str], csv_path: Path = CSV_PATH
) -> dict[str, dict[str, str]]:
    """Find each symbol's latest non-Indices sector and market cap."""
    if not invested_symbols:
        return {}

    data = _load_backtest_data(csv_path)
    is_indices = data["Sector"].str.casefold().eq("indices").fillna(False)
    invested_rows = data[
        data["Symbol"].isin(invested_symbols)
        & data["Sector"].notna()
        & ~is_indices
    ]
    latest_rows = invested_rows.sort_values("_date", kind="stable").drop_duplicates(
        "Symbol", keep="last"
    )
    return {
        str(row.Symbol): {
            "sector": str(row.Sector),
            "market_cap": str(row.MarketCap or ""),
        }
        for row in latest_rows.itertuples(index=False)
    }


def build_sector_summary(csv_path: Path = CSV_PATH) -> dict[str, Any]:
    """Rank sectors by distinct symbols for the latest three data months."""
    data = _load_backtest_data(csv_path)

    month_periods = pd.period_range(
        end=data["_month"].max(), periods=3, freq="M"
    )
    index_rows = data["Sector"].str.casefold().eq("indices").fillna(False)
    stock_data = data[~index_rows]
    selected = stock_data[stock_data["_month"].isin(month_periods)]

    months: list[dict[str, Any]] = []
    for period in month_periods:
        month_data = selected[selected["_month"] == period]
        month_weeks = pd.period_range(
            start=period.start_time.to_period("W-SUN"),
            end=period.end_time.to_period("W-SUN"),
            freq="W-SUN",
        )
        classified_data = month_data[month_data["Sector"].notna()].drop_duplicates(
            ["Sector", "Symbol"]
        )
        classified_symbols = set(classified_data["Symbol"])
        unclassified_symbols = set(
            month_data.loc[month_data["Sector"].isna(), "Symbol"]
        ).difference(classified_symbols)
        sector_counts = (
            classified_data.groupby("Sector")["Symbol"]
            .nunique()
            .sort_values(ascending=False)
        )
        total_sector_memberships = int(sector_counts.sum())
        sectors = [
            {
                "rank": rank,
                "name": str(sector),
                "stock_count": int(stock_count),
                "share": (
                    stock_count / total_sector_memberships * 100
                    if total_sector_memberships
                    else 0
                ),
                "symbols": sorted(
                    month_data.loc[month_data["Sector"] == sector, "Symbol"]
                    .astype(str)
                    .unique()
                    .tolist()
                ),
                "weekly_stocks": _build_weekly_stocks(
                    month_data, str(sector), period, month_weeks
                ),
            }
            for rank, (sector, stock_count) in enumerate(
                sorted(
                    sector_counts.items(),
                    key=lambda item: (-int(item[1]), str(item[0]).casefold()),
                ),
                start=1,
            )
        ]
        weekly_rankings = _build_weekly_rankings(
            month_data, period, month_weeks
        )
        months.append(
            {
                "key": str(period),
                "label": period.strftime("%B %Y"),
                "total_stocks": int(month_data["Symbol"].nunique()),
                "unclassified_stocks": len(unclassified_symbols),
                "sector_count": len(sectors),
                "sectors": sectors,
                "weekly_rankings": weekly_rankings,
            }
        )

    return {
        "months": months,
        "latest_month": months[-1],
        "monthly_stock_count": sum(month["total_stocks"] for month in months),
        "unclassified_stock_count": sum(
            month["unclassified_stocks"] for month in months
        ),
    }


def _build_weekly_stocks(
    month_data: pd.DataFrame, sector: str, month: pd.Period, weeks: pd.PeriodIndex
) -> list[dict[str, Any]]:
    """Return each calendar week's observed stocks, with no carry-forward."""
    weekly_stocks = []
    for week_number, week in enumerate(weeks, start=1):
        week_data = month_data[
            (month_data["_week"] == week) & (month_data["Sector"] == sector)
        ]
        symbols = sorted(week_data["Symbol"].astype(str).unique().tolist())
        market_caps = (
            week_data.drop_duplicates("Symbol")
            .set_index("Symbol")["MarketCap"]
            .to_dict()
        )
        weekly_stocks.append(
            {
                "number": week_number,
                "label": f"Week {week_number}",
                "date_range": _week_date_range(month, week),
                "stock_count": len(symbols),
                "symbols": symbols,
                "market_caps": {
                    symbol: str(market_caps.get(symbol) or "") for symbol in symbols
                },
            }
        )
    return weekly_stocks


def _week_date_range(month: pd.Period, week: pd.Period) -> str:
    """Format the calendar week after clipping it to its month."""
    first_day = max(month.start_time.normalize(), week.start_time.normalize())
    last_day = min(month.end_time.normalize(), week.end_time.normalize())
    first_label = f"{first_day.strftime('%b')} {first_day.day}"
    return first_label if first_day == last_day else f"{first_label}–{last_day.day}"


def _build_weekly_rankings(
    month_data: pd.DataFrame, month: pd.Period, weeks: pd.PeriodIndex
) -> list[dict[str, Any]]:
    """Rank classified sectors by distinct stocks observed in each week."""
    weekly_rankings = []
    for week_number, week in enumerate(weeks, start=1):
        week_data = month_data[month_data["_week"] == week]
        classified = week_data[week_data["Sector"].notna()].drop_duplicates(
            ["Sector", "Symbol"]
        )
        counts = classified.groupby("Sector")["Symbol"].nunique()
        if counts.empty:
            continue

        market_cap_counts = (
            classified.groupby(["Sector", "MarketCap"])["Symbol"]
            .nunique()
            .to_dict()
        )
        total_sector_memberships = int(counts.sum())
        ranked_sectors = sorted(
            counts.items(),
            key=lambda item: (-int(item[1]), str(item[0]).casefold()),
        )
        sectors = [
            {
                "rank": rank,
                "name": str(sector),
                "stock_count": int(stock_count),
                "share": int(stock_count) / total_sector_memberships * 100,
                "market_caps": {
                    label: int(market_cap_counts.get((sector, label), 0))
                    for label in MARKET_CAP_LABELS.values()
                },
            }
            for rank, (sector, stock_count) in enumerate(ranked_sectors, start=1)
        ]
        weekly_rankings.append(
            {
                "number": week_number,
                "label": f"Week {week_number}",
                "date_range": _week_date_range(month, week),
                "total_stocks": int(week_data["Symbol"].nunique()),
                "sector_count": len(sectors),
                "sectors": sectors,
            }
        )
    return weekly_rankings


def load_stock_details_lookup(
    masterdata_path: Path = MASTERDATA_PATH,
) -> dict[str, dict[str, str]]:
    """Load symbol-to-sector, industry, and company-name mappings."""
    with pd.ExcelFile(masterdata_path) as workbook:
        stock_sheets = [
            sheet
            for sheet in workbook.sheet_names
            if sheet.casefold()
            not in {name.casefold() for name in NON_STOCK_SHEET_NAMES}
        ]
        if not stock_sheets:
            return {}
        worksheets = pd.read_excel(
            workbook,
            sheet_name=stock_sheets,
            usecols=lambda column: str(column).strip()
            in {"Symbol", "Sector", "Industry", "Name"},
            dtype="string",
        )
    normalized_worksheets = []
    for sheet_name, worksheet in worksheets.items():
        missing_columns = {"Symbol", "Industry"}.difference(worksheet.columns)
        if missing_columns:
            raise ValueError(
                f"The '{sheet_name}' worksheet is missing required column(s): "
                + ", ".join(sorted(missing_columns))
            )
        if "Name" not in worksheet.columns:
            worksheet["Name"] = ""
        if "Sector" not in worksheet.columns:
            worksheet["Sector"] = ""
        normalized_worksheets.append(
            worksheet[["Symbol", "Sector", "Industry", "Name"]]
        )

    stock_rows = pd.concat(normalized_worksheets, ignore_index=True)
    stock_rows["Symbol"] = stock_rows["Symbol"].fillna("").str.strip().str.upper()
    for column in ("Sector", "Industry", "Name"):
        stock_rows[column] = stock_rows[column].fillna("").str.strip()
    stock_rows = stock_rows[stock_rows["Symbol"].ne("")].drop_duplicates(
        "Symbol", keep="first"
    )
    return {
        row.Symbol: {
            "sector": row.Sector,
            "industry": row.Industry,
            "name": row.Name,
        }
        for row in stock_rows.itertuples(index=False)
    }


def load_industry_lookup(
    masterdata_path: Path = MASTERDATA_PATH,
) -> dict[str, str]:
    """Load symbol-to-industry mappings from every master-data worksheet."""
    stock_details = load_stock_details_lookup(masterdata_path)
    return {
        symbol: details["industry"] for symbol, details in stock_details.items()
    }


def _render_sector_row(
    sector: dict[str, Any], max_count: int, month: dict[str, Any]
) -> str:
    """Render a ranked sector with its monthly stock list and detail-page link."""
    count = sector["stock_count"]
    bar_width = count / max_count * 100 if max_count else 0
    month_label = month["label"]
    weekly_blocks = _render_weekly_blocks(sector["weekly_stocks"])
    detail_url = (
        f"/sector/{month['key']}?sector={quote(sector['name'], safe='')}"
    )
    return (
        "<li class='sector-row'>"
        f"<span class='rank'>{sector['rank']:02}</span>"
        "<div class='sector-row-main'><details class='sector-details'><summary>"
        "<div class='sector-info'>"
        f"<div class='sector-heading'><strong>{html.escape(sector['name'])}</strong>"
        f"<span>{count:,} stocks</span></div>"
        f"<div class='bar-track'><span style='width:{bar_width:.2f}%'></span></div>"
        "</div>"
        f"<span class='share'>{sector['share']:.1f}%</span>"
        "</summary>"
        f"<div class='stocks-panel'><div class='stocks-panel-heading'>"
        f"<strong>Stocks by week in {html.escape(month_label)}</strong>"
        f"<span>{count:,} distinct symbols</span></div>"
        f"{weekly_blocks}</div></details>"
        f"<a class='open-sector' href='{detail_url}' target='_blank' "
        "rel='noopener noreferrer' aria-label='Open "
        f"{html.escape(sector['name'], quote=True)} stocks for "
        f"{html.escape(month_label, quote=True)} in a new tab'>"
        "Open in new tab <span aria-hidden='true'>↗</span></a></div>"
        "</li>"
    )


def _render_weekly_blocks(weeks: list[dict[str, Any]]) -> str:
    """Render independent weekly groups for a sector."""
    blocks = []
    for week in weeks:
        chips = "".join(
            _render_tradingview_link(
                symbol, "ticker-chip", week["market_caps"].get(symbol, "")
            )
            for symbol in week["symbols"]
        )
        contents = (
            f"<div class='ticker-chips'>{chips}</div>"
            if chips
            else "<p class='empty-week'>No stocks in this week.</p>"
        )
        blocks.append(
            "<section class='week-block'>"
            "<div class='week-heading'>"
            f"<strong>{week['label']}</strong>"
            f"<span>{html.escape(week['date_range'])} · "
            f"{week['stock_count']} stocks</span></div>"
            f"{contents}</section>"
        )
    return "".join(blocks)


def _render_month(month: dict[str, Any]) -> str:
    """Render one month card with its leader and full sector ranking."""
    sectors = month["sectors"]
    if sectors:
        leader = sectors[0]
        leader_html = (
            "<div class='leader'>"
            "<span class='leader-label'>Leading sector</span>"
            f"<strong>{html.escape(leader['name'])}</strong>"
            f"<span>{leader['stock_count']:,} distinct stocks</span>"
            "</div>"
        )
        rows = "".join(
            _render_sector_row(sector, leader["stock_count"], month)
            for sector in sectors
        )
    else:
        empty_message = (
            "No stocks in this month."
            if month["total_stocks"] == 0
            else "No sector classifications available."
        )
        leader_html = (
            "<div class='leader empty-leader'>"
            f"<span class='leader-label'>{empty_message}</span></div>"
        )
        rows = "<li class='empty-ranking'>No sectors to rank.</li>"
    unclassified_note = (
        f"<p class='unclassified'>{month['unclassified_stocks']:,} stock(s) "
        "without a sector classification are excluded from the ranking.</p>"
        if month["unclassified_stocks"]
        else ""
    )

    return (
        f"<section class='month-card' id='month-{month['key']}'>"
        "<div class='month-header'>"
        f"<div><span class='eyebrow'>MONTHLY BREAKDOWN</span><h2>{month['label']}</h2></div>"
        f"<div class='month-total'><strong>{month['total_stocks']:,}</strong>"
        "<span>distinct stocks</span></div></div>"
        f"{leader_html}"
        f"{unclassified_note}"
        "<div class='ranking-heading'><h3>Sector ranking</h3>"
        "<span>Ranked by unique stocks</span></div>"
        f"<ol class='ranking'>{rows}</ol>"
        "</section>"
    )


def _render_market_cap_badges(market_caps: dict[str, int]) -> str:
    """Render the familiar rounded market-cap count badges."""
    return "".join(
        "<span class='market-cap-badge "
        f"{css_class}'><span>{short_label}</span>"
        f"<strong>{market_caps[label]:,}</strong></span>"
        for label, short_label, css_class in (
            ("Large Cap", "Large", "large-cap"),
            ("Mid Cap", "Mid", "mid-cap"),
            ("Small Cap", "Small", "small-cap"),
        )
    )


def _render_weekly_leaderboard(
    month: dict[str, Any], week: dict[str, Any]
) -> str:
    """Render a week with every sector ranked by its distinct stock count."""
    max_count = week["sectors"][0]["stock_count"]
    rows = []
    for sector in week["sectors"]:
        detail_url = (
            f"/sector/{month['key']}?sector={quote(sector['name'], safe='')}"
        )
        bar_width = sector["stock_count"] / max_count * 100
        market_cap_badges = _render_market_cap_badges(sector["market_caps"])
        rows.append(
            "<tr class='weekly-rank-row'>"
            f"<td class='weekly-rank'>{sector['rank']:02}</td>"
            "<td class='weekly-sector'><div class='weekly-sector-name'>"
            f"<a href='{detail_url}'>{html.escape(sector['name'])}</a></div>"
            f"<div class='market-cap-counts'>{market_cap_badges}</div></td>"
            f"<td class='weekly-count'>{sector['stock_count']:,}</td>"
            f"<td><div class='weekly-bar'><span style='width:{bar_width:.2f}%'>"
            "</span></div></td>"
            f"<td class='weekly-share'>{sector['share']:.1f}%</td>"
            "</tr>"
        )
    return (
        "<article class='weekly-card'>"
        "<header class='weekly-card-heading'>"
        f"<div><span class='eyebrow'>WEEKLY BREAKDOWN</span>"
        f"<h3>{week['label']}</h3></div>"
        f"<div class='weekly-date'><strong>{html.escape(week['date_range'])}</strong>"
        f"<span>{week['total_stocks']:,} distinct stocks scanned</span></div>"
        "</header>"
        "<div class='weekly-table-wrap'><table class='weekly-table'>"
        "<thead><tr><th>Rank</th><th>Sector and market-cap mix</th><th>Stocks</th>"
        "<th>Relative size</th><th>Share</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        "</article>"
    )


def _render_weekly_top_five_chart(month: dict[str, Any]) -> str:
    """Render a month as week-by-week top-five sector bars with rank movement."""
    weeks = month["weekly_rankings"]
    if not weeks:
        return ""

    top_sectors = [
        sector
        for week in weeks
        for sector in week["sectors"][:5]
    ]
    max_count = max(sector["stock_count"] for sector in top_sectors)
    previous_ranks: dict[str, int] = {}
    week_charts = []
    for week in weeks:
        entries = []
        current_ranks = {}
        for sector in week["sectors"][:5]:
            name = sector["name"]
            rank = sector["rank"]
            current_ranks[name] = rank
            previous_rank = previous_ranks.get(name)
            if previous_rank is None:
                if previous_ranks:
                    movement = "NEW"
                    movement_title = "Entered the top five this week"
                    movement_class = "new"
                else:
                    movement = "START"
                    movement_title = "Starting position this month"
                    movement_class = "start"
            elif previous_rank > rank:
                change = previous_rank - rank
                movement = f"↑{change}"
                movement_title = (
                    f"Moved up {change} rank(s) since the previous populated week"
                )
                movement_class = "up"
            elif previous_rank < rank:
                change = rank - previous_rank
                movement = f"↓{change}"
                movement_title = (
                    f"Moved down {change} rank(s) since the previous populated week"
                )
                movement_class = "down"
            else:
                movement = "="
                movement_title = "Held the same rank as the previous populated week"
                movement_class = "same"

            detail_url = (
                f"/sector/{month['key']}?sector={quote(name, safe='')}"
            )
            bar_width = sector["stock_count"] / max_count * 100
            market_cap_badges = _render_market_cap_badges(sector["market_caps"])
            entries.append(
                "<li class='top-five-entry'>"
                f"<span class='top-five-rank' aria-label='Rank {rank}'>"
                f"{rank:02}</span>"
                "<div class='top-five-sector'>"
                "<div class='top-five-sector-heading'>"
                f"<a href='{detail_url}' title='{html.escape(name, quote=True)}'>"
                f"{html.escape(name)}</a>"
                f"<span class='rank-movement {movement_class}' "
                f"aria-label='{movement_title}' title='{movement_title}'>"
                f"{movement}</span></div>"
                "<div class='top-five-bar'><span "
                f"style='width:{bar_width:.2f}%'></span></div>"
                f"<div class='top-five-market-caps' "
                f"aria-label='Market-cap counts for {html.escape(name, quote=True)}'>"
                f"{market_cap_badges}</div></div>"
                f"<span class='top-five-count'>{sector['stock_count']:,}</span>"
                "</li>"
            )
        week_charts.append(
            "<article class='top-five-week'>"
            "<header class='top-five-week-heading'>"
            f"<h4>{html.escape(week['label'])}</h4>"
            f"<span>{html.escape(week['date_range'])}</span></header>"
            f"<ol class='top-five-list'>{''.join(entries)}</ol></article>"
        )
        previous_ranks = current_ranks

    return (
        "<section class='top-five-chart' "
        f"aria-label='Top five sectors by week in {html.escape(month['label'])}'>"
        "<header class='top-five-chart-heading'><div>"
        "<h3>Weekly top five sectors</h3>"
        "<p>Bars compare distinct stocks across the month; rank badges and arrows "
        "show each sector's position and movement.</p></div>"
        "<span class='top-five-scale'>Longer bar = more stocks</span></header>"
        f"<div class='top-five-weeks'>{''.join(week_charts)}</div>"
        "</section>"
    )


def _render_weekly_month_chart(month: dict[str, Any]) -> str:
    """Render one month heading and its top-five weekly chart."""
    chart = _render_weekly_top_five_chart(month)
    return (
        f"<section class='weekly-month' id='weekly-month-{month['key']}'>"
        f"<header class='weekly-month-heading'><h2>{html.escape(month['label'])}</h2>"
        f"<span>{len(month['weekly_rankings'])} populated weeks</span></header>"
        f"{chart}</section>"
    )


def _render_weekly_month_rankings(month: dict[str, Any]) -> str:
    """Render all ranked sectors for each week in a month."""
    week_cards = "".join(
        _render_weekly_leaderboard(month, week)
        for week in reversed(month["weekly_rankings"])
    )
    if not week_cards:
        week_cards = (
            "<p class='weekly-empty'>No classified stocks were recorded this month.</p>"
        )
    return (
        "<section class='weekly-month-rankings'>"
        f"<header class='weekly-rankings-month-heading'><h3>"
        f"{html.escape(month['label'])}</h3>"
        f"<span>{len(month['weekly_rankings'])} populated weeks</span></header>"
        f"{week_cards}</section>"
    )


@app.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    """Show the latest three-month sector dashboard."""
    summary = build_sector_summary()
    months = summary["months"]
    latest = summary["latest_month"]
    leader = latest["sectors"][0] if latest["sectors"] else None
    leader_name = html.escape(leader["name"]) if leader else "No data"
    leader_count = leader["stock_count"] if leader else 0
    month_links = "".join(
        f"<a href='#month-{month['key']}'>{month['label']}</a>" for month in months
    )
    month_cards = "".join(_render_month(month) for month in months)
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Sector Pulse | Stock Scanner</title>
<style>
:root {{ color-scheme: light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --accent:#6558e8; --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
html {{ scroll-behavior:smooth; }}
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }}
a {{ color:inherit; }}
.shell {{ width:100%; max-width:1700px; margin:auto;
  padding:34px clamp(18px,2.4vw,40px) 64px; }}
.topbar {{ display:flex; justify-content:space-between; align-items:center; gap:20px; }}
.brand {{ display:flex; align-items:center; gap:12px; font-size:14px; font-weight:750; }}
.brand-mark {{ width:38px; height:38px; border-radius:12px; display:grid;
  place-items:center; background:var(--ink); color:var(--mint); font-weight:900; }}
.actions {{ display:flex; flex-wrap:wrap; align-items:center; gap:10px; color:#d5dcf2; }}
.refresh {{ padding:9px 14px; color:white; background:#293956; border-radius:9px;
  text-decoration:none; font-size:13px; font-weight:650; }}
.weekly-button {{ padding:9px 14px; color:white; background:var(--accent);
  border:1px solid #8177f0; border-radius:9px; text-decoration:none;
  font-size:13px; font-weight:700; }}
.weekly-button:hover {{ background:#5145d2; }}
.hero {{ margin-top:28px; padding:32px 36px; border-radius:20px; color:white;
  background:radial-gradient(ellipse at 86% 20%, #414b82 0, transparent 37%), #101b2d;
  display:flex; align-items:center; justify-content:space-between; gap:24px;
  box-shadow:0 16px 38px #1926441f; }}
.eyebrow {{ color:#939db5; font-size:10px; font-weight:800; letter-spacing:1.55px; }}
.hero .eyebrow {{ color:#b3bad0; }}
h1 {{ margin:7px 0 8px; font-size:clamp(28px,4vw,40px); line-height:1.13;
  letter-spacing:-1.5px; }}
.hero p {{ margin:0; color:#c5ccdd; }}
.hero-note {{ margin-top:12px !important; color:#aab4ca !important; font-size:12px; }}
.hero-leader {{ min-width:210px; padding:18px 20px; border:1px solid #ffffff24;
  border-radius:14px; background:#ffffff0b; }}
.hero-leader span {{ display:block; color:#b9c3d6; font-size:12px; }}
.hero-leader strong {{ display:block; margin:4px 0; color:var(--mint); font-size:22px; }}
.hero-leader b {{ font-size:13px; }}
.summary-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr));
  gap:14px; margin:18px 0 30px; }}
.metric {{ padding:18px 20px; border:1px solid var(--line); border-radius:14px;
  background:white; }}
.metric span {{ display:block; color:var(--muted); font-size:12px; }}
.metric strong {{ display:block; margin-top:3px; font-size:23px; letter-spacing:-.4px; }}
.month-nav {{ display:flex; flex-wrap:wrap; align-items:center; gap:10px; margin-bottom:16px; }}
.month-nav-label {{ margin-right:4px; color:var(--muted); font-size:12px; font-weight:700; }}
.month-nav a {{ padding:7px 11px; border:1px solid var(--line); border-radius:999px;
  background:white; color:#49566d; font-size:12px; font-weight:650; text-decoration:none; }}
.months {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:16px;
  align-items:start; }}
.month-card {{ min-width:0; overflow:hidden; padding:21px 20px; border:1px solid var(--line);
  border-radius:17px; background:white; box-shadow:0 6px 18px #25334b08;
  scroll-margin-top:16px; }}
.month-header {{ display:flex; justify-content:space-between; align-items:center; gap:12px; }}
.month-header h2 {{ margin:2px 0 0; font-size:21px; letter-spacing:-.5px; }}
.month-total {{ text-align:right; }}
.month-total strong {{ display:block; font-size:19px; line-height:1.1; }}
.month-total span {{ color:var(--muted); font-size:10px; }}
.leader {{ display:flex; flex-direction:column; margin-top:17px; padding:15px 16px;
  border-radius:12px; background:#f0efff; }}
.leader-label {{ color:#6f70a1; font-size:10px; font-weight:800;
  letter-spacing:1.1px; text-transform:uppercase; }}
.leader strong {{ margin-top:3px; color:#39318e; font-size:20px; }}
.leader>span:last-child {{ color:#6e6c95; font-size:12px; }}
.empty-leader {{ min-height:86px; justify-content:center; }}
.ranking-heading {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:8px; margin:20px 0 6px; }}
.ranking-heading h3 {{ margin:0; font-size:14px; }}
.ranking-heading span {{ color:var(--muted); font-size:10px; }}
.ranking {{ list-style:none; margin:0; padding:0; }}
.sector-row {{ display:grid; grid-template-columns:27px minmax(0,1fr);
  align-items:start; gap:9px; padding:10px 0; border-top:1px solid #f0f2f6; }}
.rank {{ color:#929bb0; font:700 11px ui-monospace, SFMono-Regular, Menlo, monospace; }}
.sector-row-main {{ display:grid; grid-template-columns:minmax(0,1fr) auto;
  align-items:start; gap:8px; min-width:0; }}
.sector-details {{ min-width:0; }}
.sector-details summary {{ display:grid; grid-template-columns:minmax(0,1fr) 44px 12px;
  align-items:center; gap:9px; cursor:pointer; list-style:none; }}
.sector-details summary::-webkit-details-marker {{ display:none; }}
.sector-details summary::after {{ content:"+"; color:#7b8498; text-align:center; }}
.sector-details[open] summary::after {{ content:"−"; color:#5549cb; }}
.sector-details[open] .sector-heading strong {{ color:#5549cb; }}
.sector-info {{ min-width:0; }}
.sector-heading {{ display:flex; justify-content:space-between; gap:6px; align-items:baseline; }}
.sector-heading strong {{ overflow:hidden; color:#283650; font-size:12px;
  text-overflow:ellipsis; white-space:nowrap; }}
.sector-heading span {{ flex:none; color:#55627a; font-size:11px; font-weight:750; }}
.bar-track {{ height:4px; margin-top:6px; overflow:hidden; border-radius:8px; background:#edf0f7; }}
.bar-track span {{ display:block; height:100%; min-width:2px; border-radius:8px;
  background:linear-gradient(90deg,#7468f0,#a79eff); }}
.sector-row:first-child .bar-track span {{ background:linear-gradient(90deg,#6255df,#9a8fff); }}
.share {{ color:#8a93a7; text-align:right; font-size:10px; }}
.stocks-panel {{ margin:12px 0 4px; padding:13px; border:1px solid #e8eaff;
  border-radius:11px; background:linear-gradient(145deg,#f8f8ff,#f4f6fb); }}
.stocks-panel-heading {{ display:flex; justify-content:space-between; align-items:center;
  gap:8px; margin-bottom:10px; color:#39465f; font-size:11px; }}
.stocks-panel-heading span {{ color:#8992a6; font-size:10px; }}
.week-block {{ margin-top:9px; padding:10px; border:1px solid #e9edf4;
  border-radius:9px; background:white; }}
.week-heading {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:8px; margin-bottom:8px; color:#3e4b64; font-size:10px; }}
.week-heading span {{ color:#8992a6; font-size:9px; }}
.ticker-chips {{ display:flex; flex-wrap:wrap; gap:6px; }}
.ticker-chip {{ padding:4px 8px; border:1px solid #e5e8f2; border-radius:6px;
  background:white; color:#34425b; font:650 10px ui-monospace, SFMono-Regular, Menlo, monospace;
  display:inline-flex; align-items:center; gap:6px; text-decoration:none; }}
.ticker-chip:hover {{ border-color:#c8c4f5; color:#5549cb; }}
.ticker-market-cap {{ padding:2px 5px; border:1px solid #dfe4ee; border-radius:999px;
  color:#65728a; background:#f7f8fc; font:700 8px/1.2 Inter,ui-sans-serif,system-ui,sans-serif; }}
.week-block .ticker-chip {{ background:#f7f8fc; }}
.empty-week {{ margin:0; color:#929bb0; font-size:10px; }}
.open-sector {{ display:inline-flex; align-items:center; align-self:center; gap:5px;
  margin-top:0;
  padding:6px 9px; border:1px solid #e4e6f4; border-radius:7px; color:#5c55b5;
  background:#fafaff; font-size:10px; font-weight:700; text-decoration:none; }}
.open-sector:hover {{ border-color:#c8c4f5; background:#f2f0ff; }}
.empty-ranking {{ padding:18px 0; color:var(--muted); font-size:13px; }}
.unclassified {{ margin:11px 0 0; color:#8a5b21; font-size:11px; }}
.footer {{ margin-top:18px; color:#8b95a8; font-size:11px; }}
.footer a {{ color:#6558e8; text-decoration:none; }}
@media(max-width:1080px) {{ .months {{ grid-template-columns:1fr; }}
  .month-card {{ padding:22px 24px; }} .ranking {{ display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr)); column-gap:22px; }} }}
@media(max-width:650px) {{ .shell {{ padding:20px 14px 40px; }}
  .hero {{ align-items:flex-start; flex-direction:column; padding:24px 21px; }}
  .hero-leader {{ width:100%; }} .summary-grid {{ gap:8px; }}
  .metric {{ padding:13px 12px; }} .metric strong {{ font-size:18px; }}
  .ranking {{ display:block; }} .month-card {{ padding:18px 16px; }}
  .topbar {{ align-items:flex-start; }} .actions {{ justify-content:flex-end; gap:7px; }}
  .refresh, .weekly-button {{ padding:8px 10px; font-size:10px; }} }}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="shell">
{_render_primary_navigation("dashboard", include_refresh=True)}
<section class="hero"><div><span class="eyebrow">BACKTEST SECTOR OVERVIEW</span>
<h1>Where the stocks are.</h1>
<p>See which sectors are showing up most in your monthly stock selection.</p>
<p class="hero-note">Latest three calendar months available in the CSV · duplicate scan rows count once per stock and sector</p>
</div><div class="hero-leader"><span>LEADING IN {latest['label'].upper()}</span>
<strong>{leader_name}</strong><b>{leader_count:,} distinct stocks</b></div></section>
<section class="summary-grid" aria-label="Dashboard summary">
<div class="metric"><span>Months shown</span><strong>3</strong></div>
<div class="metric"><span>Latest month</span><strong>{latest['label']}</strong></div>
<div class="metric"><span>Stocks across monthly views</span>
<strong>{summary['monthly_stock_count']:,}</strong></div></section>
<nav class="month-nav" aria-label="Jump to a month"><span class="month-nav-label">JUMP TO</span>
{month_links}</nav>
<section class="months" aria-label="Monthly sector rankings">{month_cards}</section>
<footer class="footer">Counts are distinct symbols per sector within each month. Sector share is the proportion of all sector stock counts that month. Missing sector classifications are excluded and noted on each month.
&nbsp;·&nbsp; <a href="/api/sector-summary">View dashboard data (JSON)</a></footer>
</main>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


def _zerodha_number(value: Any) -> float | None:
    """Convert an account value to a finite number for display."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _format_zerodha_amount(value: float | None) -> str:
    """Format a rupee amount or show that the account did not provide one."""
    if value is None:
        return "—"
    return f"₹{value:,.2f}"


DAILY_INDICATOR_SCRIPT = """
<script>
(() => {
  const tables = [...document.querySelectorAll("table[data-indicator-endpoint]")];
  const rowClasses = new Map([
    ["DOWNTREND", "signal-down"], ["MIXED", "signal-wait"],
    ["RS_OK_WAIT_RSI", "signal-wait"], ["RSI_OK_WAIT_RS", "signal-wait"],
    ["BUY", "signal-buy"], ["STRONG_BUY", "signal-strong"]
  ]);
  const sectorRowClasses = new Map([
    ["STRONG_BUY", "sector-green"], ["BUY", "sector-green"],
    ["DOWNTREND", "sector-red"], ["RS_OK_WAIT_RSI", "sector-yellow"],
    ["RSI_OK_WAIT_RS", "sector-yellow"], ["MIXED", "sector-light-yellow"]
  ]);
  const priorities = {
    portfolio: new Map([
      ["DOWNTREND", 0], ["MIXED", 1], ["RS_OK_WAIT_RSI", 1],
      ["RSI_OK_WAIT_RS", 1], ["BUY", 2], ["STRONG_BUY", 3],
      ["UP_OR_SIDEWAYS", 4]
    ]),
    sector: new Map([
      ["STRONG_BUY", 0], ["BUY", 1], ["MIXED", 2],
      ["RS_OK_WAIT_RSI", 2], ["RSI_OK_WAIT_RS", 2],
      ["UP_OR_SIDEWAYS", 2], ["DOWNTREND", 4]
    ])
  };
  priorities.shortlist = priorities.sector;
  const groups = new Map();
  for (const table of tables) {
    for (const body of table.tBodies) {
      [...body.rows].forEach((row, index) => {
        row.dataset.indicatorOrder = index;
        const cell = row.querySelector(".daily-indicator");
        if (!cell) return;
        const key = JSON.stringify([cell.dataset.exchange, cell.dataset.symbol]);
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(cell);
      });
      body.addEventListener("focusout", () => {
        if (body.dataset.sortPending) setTimeout(() => sortBody(body), 0);
      });
    }
  }
  function isTyping(body) {
    const active = document.activeElement;
    return body.contains(active)
      && active.matches("textarea, input:not([type=checkbox]):not([type=radio])");
  }
  function sortBody(body) {
    const mode = body.closest("table").dataset.indicatorSort;
    if (!mode) return;
    // Only hold the order while a note is being typed; other focus must not block sorting.
    if (isTyping(body)) {
      body.dataset.sortPending = "true";
      return;
    }
    delete body.dataset.sortPending;
    const active = document.activeElement;
    const fallback = mode === "portfolio" ? 5 : 3;
    const ranks = priorities[mode];
    const speed = row => mode === "portfolio" ? 0 : Number(row.dataset.speedScore ?? -1);
    const rows = [...body.rows].sort((a, b) =>
      (ranks.get(a.dataset.indicatorStatus) ?? fallback)
        - (ranks.get(b.dataset.indicatorStatus) ?? fallback)
        || speed(b) - speed(a)
        || Number(a.dataset.indicatorOrder) - Number(b.dataset.indicatorOrder)
    );
    rows.forEach((row, index) => {
      if (body.rows[index] !== row) body.insertBefore(row, body.rows[index]);
    });
    body.querySelectorAll(".investment-sno").forEach((cell, index) => {
      cell.textContent = index + 1;
    });
    if (body.contains(active) && document.activeElement !== active)
      active.focus({ preventScroll: true });
  }
  async function loadIndicator(cells) {
    cells = cells.filter(cell => cell.isConnected);
    if (!cells.length) return;
    const first = cells[0];
    try {
      if (!["NSE", "BSE"].includes(first.dataset.exchange))
        throw new Error("Exchange not provided or unsupported.");
      const query = new URLSearchParams({
        symbol: first.dataset.symbol, exchange: first.dataset.exchange
      });
      const endpoint = first.closest("table").dataset.indicatorEndpoint;
      const response = await fetch(`${endpoint}?${query}`);
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Indicator unavailable");
      if (typeof result.status !== "string" || !result.status.trim()
          || typeof result.as_of !== "string" || !result.as_of)
        throw new Error("Indicator response is incomplete.");
      for (const cell of cells) {
        if (!cell.isConnected) continue;
        const row = cell.closest("tr");
        row.dataset.indicatorStatus = result.status;
        const sortMode = row.closest("table").dataset.indicatorSort;
        const rowClass = sortMode === "portfolio" ? rowClasses.get(result.status)
          : sortMode === "sector" ? sectorRowClasses.get(result.status) : undefined;
        if (rowClass) row.classList.add(rowClass);
        const speedCell = row.querySelector(".speed-score");
        if (speedCell) {
          if (result.speed_score) {
            row.dataset.speedScore = result.speed_score;
            const score = document.createElement("strong");
            score.textContent = result.speed_score;
            const label = document.createElement("small");
            label.textContent = result.speed_label;
            speedCell.replaceChildren(score, label);
            speedCell.title = result.speed_details || "";
          } else {
            speedCell.textContent = "—";
            speedCell.title = "Not enough daily data for a speed score.";
          }
        }
        cell.textContent = result.status.replaceAll("_", " ");
        const date = document.createElement("small");
        date.textContent = `Daily · ${result.as_of}` +
          (result.lookup_symbol !== result.symbol ? ` · using ${result.exchange}:${result.lookup_symbol}` : "");
        cell.append(date);
      }
    } catch (error) {
      for (const cell of cells) {
        if (!cell.isConnected) continue;
        cell.textContent = "Unavailable";
        cell.title = error.message || "Could not load daily indicator.";
        cell.classList.add("unavailable");
        const speedCell = cell.closest("tr").querySelector(".speed-score");
        if (speedCell) speedCell.textContent = "—";
      }
    }
    for (const body of new Set(cells.filter(cell => cell.isConnected).map(cell => cell.closest("tbody"))))
      sortBody(body);
  }
  const pending = [...groups.values()];
  async function worker() {
    while (pending.length) await loadIndicator(pending.shift());
  }
  const workerCount = Math.min(2, pending.length);
  Promise.all(Array.from({ length: workerCount }, worker)).then(() => {
    for (const table of tables) for (const body of table.tBodies) sortBody(body);
  });
})();
</script>
"""


def _render_zerodha_holding(
    holding: dict[str, Any],
    sector: str,
    details: dict[str, str],
) -> tuple[str, float | None, float | None]:
    """Render one Kite holding row and return its cost and P&L."""
    symbol = str(holding.get("tradingsymbol") or "").strip().upper()
    exchange = str(holding.get("exchange") or "").strip().upper()
    company_name = details.get("name", "")
    escaped_name = html.escape(company_name) if company_name else "Name unavailable"
    escaped_sector = html.escape(sector) if sector else "—"
    industry = details.get("industry", "")
    escaped_industry = html.escape(industry.title()) if industry else "—"

    quantity = (_zerodha_number(holding.get("quantity")) or 0) + (
        _zerodha_number(holding.get("t1_quantity")) or 0
    )
    average_price = _zerodha_number(holding.get("average_price"))
    invested_amount = (
        average_price * quantity if average_price is not None else None
    )
    pnl = _zerodha_number(holding.get("pnl"))
    if pnl is None:
        pnl_class, pnl_label, pnl_display = "unavailable", "Unavailable", "—"
    else:
        pnl_class = "profit" if pnl > 0 else "loss" if pnl < 0 else "even"
        pnl_label = "Profit" if pnl > 0 else "Loss" if pnl < 0 else "Break-even"
        sign = "+" if pnl > 0 else "-" if pnl < 0 else ""
        pnl_display = f"{sign}{_format_zerodha_amount(abs(pnl))}"

    row_html = (
        "<tr>"
        f"<td class='symbol'>{_render_tradingview_link(symbol)}</td>"
        f"<td class='company'>{escaped_name}</td>"
        f"<td>{escaped_sector}</td><td>{escaped_industry}</td>"
        "<td class='buy-date' title='The original purchase date is not provided "
        "by Zerodha holdings.'>Not provided</td>"
        f"<td><span class='daily-indicator holding-indicator' data-symbol='{html.escape(symbol, quote=True)}' "
        f"data-exchange='{html.escape(exchange, quote=True)}'>Loading…</span></td>"
        "<td><span class='speed-score'>Loading…</span></td>"
        f"<td><span class='pnl-badge {pnl_class}'>{pnl_label}</span>"
        f"<strong class='pnl-value {pnl_class}'>{pnl_display}</strong></td>"
        "<td><strong class='invested-value'>"
        f"{_format_zerodha_amount(invested_amount)}</strong>"
        f"<span class='quantity'>{quantity:,.0f} shares × "
        f"{_format_zerodha_amount(average_price)} avg.</span></td></tr>"
    )
    return row_html, invested_amount, pnl


@app.get(ZERODHA_PORTFOLIO_PATH, response_class=HTMLResponse)
def zerodha_portfolio() -> Response:
    """Display Zerodha holdings within the sector dashboard application."""
    if get_todays_access_token() is None:
        return RedirectResponse("/login", status_code=303)

    try:
        kite_client = get_kite_client()
        holdings = kite_client.holdings()
    except TokenException:
        return RedirectResponse("/login", status_code=303)
    except KiteException as error:
        return HTMLResponse(
            f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Zerodha Portfolio | Stock Scanner</title><style>
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:#f4f6fb; color:#17243a;
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
.error-shell {{ max-width:1300px; margin:auto; padding:24px clamp(16px,3vw,42px); }}
.portfolio-error {{ max-width:860px; margin:34px auto; padding:24px;
  border:1px solid #f0d2d2; border-radius:14px; color:#8d3338; background:#fff3f3; }}
.portfolio-error h1 {{ margin:0 0 8px; font-size:21px; }}
.portfolio-error p {{ margin:0 0 14px; }}
.portfolio-error a {{ color:#5f58c2; font-weight:750; }}
</style></head><body><main class="error-shell">
{_render_primary_navigation("portfolio")}
<section class="portfolio-error"><h1>Unable to load Zerodha holdings</h1>
<p>{html.escape(str(error), quote=True)}</p>
<a href="/login">Refresh Zerodha login</a></section>
</main></body></html>""",
            status_code=502,
        )

    try:
        margins = kite_client.margins("equity")
        available = margins.get("available") if isinstance(margins, dict) else None
        raw_balance = available.get("live_balance") if isinstance(available, dict) else None
        balance = None if isinstance(raw_balance, bool) else _zerodha_number(raw_balance)
        if balance is None:
            balance_display = "Unavailable"
            balance_note = "Kite did not return a valid equity available balance."
        else:
            balance_display = _format_zerodha_amount(balance)
            balance_note = (
                "Equity available balance from Kite; this is not necessarily "
                "withdrawable cash."
            )
    except TokenException:
        return RedirectResponse("/login", status_code=303)
    except KiteException:
        balance_display = "Unavailable"
        balance_note = "Kite could not provide the equity available balance. Please retry."
    except RequestException:
        balance_display = "Unavailable"
        balance_note = "Could not connect to Kite for the equity available balance. Please retry."

    active_holdings = []
    for holding in holdings:
        symbol = str(holding.get("tradingsymbol") or "").strip().upper()
        quantity = (_zerodha_number(holding.get("quantity")) or 0) + (
            _zerodha_number(holding.get("t1_quantity")) or 0
        )
        if symbol and quantity > 0:
            active_holdings.append(holding)

    symbols = {
        str(holding.get("tradingsymbol") or "").strip().upper()
        for holding in active_holdings
    }
    classifications = load_latest_stock_classifications(symbols)
    stock_details = load_stock_details_lookup()
    active_holdings.sort(
        key=lambda holding: (
            classifications.get(
                str(holding.get("tradingsymbol") or "").strip().upper(), {}
            ).get("sector")
            or stock_details.get(
                str(holding.get("tradingsymbol") or "").strip().upper(), {}
            ).get("sector")
            or "Unknown",
            str(holding.get("tradingsymbol") or "").strip().upper(),
        )
    )

    rows = []
    invested_total = 0.0
    pnl_total = 0.0
    complete_invested_total = True
    complete_pnl_total = True
    for holding in active_holdings:
        symbol = str(holding.get("tradingsymbol") or "").strip().upper()
        row_html, invested_amount, pnl = _render_zerodha_holding(
            holding,
            classifications.get(symbol, {}).get("sector")
            or stock_details.get(symbol, {}).get("sector", ""),
            stock_details.get(symbol, {}),
        )
        rows.append(row_html)
        if invested_amount is None:
            complete_invested_total = False
        else:
            invested_total += invested_amount
        if pnl is None:
            complete_pnl_total = False
        else:
            pnl_total += pnl

    if not rows:
        rows.append(
            "<tr><td class='empty' colspan='9'>No active delivery holdings found.</td></tr>"
        )
    invested_display = (
        _format_zerodha_amount(invested_total)
        if complete_invested_total and active_holdings
        else "—"
    )
    pnl_display = (
        _format_zerodha_amount(pnl_total)
        if complete_pnl_total and active_holdings
        else "—"
    )
    pnl_class = "profit" if pnl_total > 0 else "loss" if pnl_total < 0 else "even"
    profit_count = sum(
        1 for holding in active_holdings if (_zerodha_number(holding.get("pnl")) or 0) > 0
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Zerodha Portfolio | Stock Scanner</title>
<style>
:root {{ --ink:#18283d; --muted:#526078; --line:#e5eaf1; --accent:#5749c9;
  --mint:#c5f36b; --paper:#f3f6fa; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; color:var(--ink); background:
  radial-gradient(ellipse at 92% 6%,#e4e9fa 0,transparent 30%),
  radial-gradient(ellipse at 3% 35%,#e9f4f0 0,transparent 27%),var(--paper);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.shell {{ max-width:1500px; margin:auto; padding:28px clamp(16px,3vw,42px) 55px; }}
.hero {{ display:flex; justify-content:space-between; align-items:center; gap:32px;
  margin:23px 0 16px; padding:34px clamp(24px,3vw,42px); border:1px solid #ffffff1a;
  border-radius:22px; color:white; background:
  radial-gradient(ellipse at 85% 4%,#49568a 0,transparent 39%),
  radial-gradient(ellipse at 50% 140%,#204c50 0,transparent 55%),#101b2d;
  box-shadow:0 18px 40px #19264420; }}
.eyebrow {{ color:#c4e68b; font-size:10px; font-weight:800; letter-spacing:1.8px; }}
h1 {{ margin:9px 0 10px; font-size:clamp(29px,4vw,41px); letter-spacing:-1.3px; line-height:1.13; }}
.hero p {{ max-width:570px; margin:0; color:#d5dceb; font-size:13px; }}
.hero-stats {{ display:flex; flex-wrap:wrap; justify-content:flex-end; gap:10px; }}
.count {{ min-width:145px; padding:16px 20px; border:1px solid #ffffff29;
  border-radius:15px; background:#ffffff0d; text-align:left; }}
.count strong {{ display:block; color:#d3f493; font-size:28px; line-height:1.15; }}
.count.balance strong {{ font-size:22px; white-space:nowrap; }}
.count span {{ display:block; margin-top:5px; color:#e0e6f2; font-size:11px; }}
.balance-note {{ max-width:230px; margin-top:6px !important; color:#d5dceb;
  font-size:10px !important; line-height:1.4; }}
.actions {{ display:flex; flex-wrap:wrap; gap:10px; margin:0 0 18px; }}
.action {{ display:inline-flex; align-items:center; min-height:40px; padding:9px 15px;
  border:1px solid #dfe5ef; border-radius:11px; color:#394962; background:white;
  font-size:12px; font-weight:750; text-decoration:none; box-shadow:0 4px 12px #25334b08; }}
.action.primary {{ border-color:#5749c9; color:white; background:#5749c9; }}
.action:hover {{ border-color:#5749c9; }} .action.primary:hover {{ background:#483bb3; }}
.action:focus-visible {{ outline:3px solid #a4a0f4; outline-offset:3px; }}
.metrics {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-bottom:24px; }}
.metric {{ padding:18px 20px; border:1px solid var(--line); border-radius:15px; background:white;
  box-shadow:0 8px 24px #25334b0a; }}
.metric span {{ display:block; color:var(--muted); font-size:11px; font-weight:650; }}
.metric strong {{ display:block; margin-top:5px; font-size:21px; letter-spacing:-.4px; }}
.metric strong.profit {{ color:#26814a; }} .metric strong.loss {{ color:#c04848; }}
.holdings-heading {{ display:flex; justify-content:space-between; align-items:flex-end;
  flex-wrap:wrap; gap:12px; margin-bottom:14px; }}
.holdings-heading h2 {{ margin:0 0 3px; font-size:20px; letter-spacing:-.4px; }}
.holdings-heading p {{ margin:0; color:var(--muted); font-size:12px; }}
.legend {{ display:flex; flex-wrap:wrap; gap:7px; }}
.legend span {{ display:inline-flex; align-items:center; gap:6px; padding:5px 9px;
  border:1px solid var(--line); border-radius:999px; background:#ffffffd9;
  color:#44516a; font-size:10px; font-weight:700; }}
.legend i {{ width:9px; height:9px; border-radius:50%; }}
.legend .down {{ background:#e28c8c; }} .legend .wait {{ background:#dfbd50; }}
.legend .buy {{ background:#83cda0; }} .legend .strong {{ background:#40ad72; }}
.note {{ margin:0 0 13px; color:var(--muted); font-size:11px; }}
.table-wrap {{ overflow-x:auto; border:1px solid #e0e6ef; border-radius:16px;
  background:white; box-shadow:0 10px 28px #25334b0c; }}
table {{ width:100%; min-width:1180px; border-collapse:collapse; text-align:left; }}
th {{ padding:15px 14px; color:#64738a; background:#f7f9fc; font-size:10px;
  font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
td {{ padding:15px 14px; border-top:1px solid #e9edf3; color:#35445b; vertical-align:middle; }}
tbody tr {{ transition:background-color .15s ease; }}
tbody tr:hover {{ background:#f7f9fc; }}
tbody tr.signal-down {{ background:#fff0ef; }}
tbody tr.signal-wait {{ background:#fff8df; }}
tbody tr.signal-buy {{ background:#edf9f1; }}
tbody tr.signal-strong {{ background:#d8f3e1; }}
tbody tr.signal-down:hover {{ background:#ffe5e3; }}
tbody tr.signal-wait:hover {{ background:#fff1c8; }}
tbody tr.signal-buy:hover {{ background:#def3e5; }}
tbody tr.signal-strong:hover {{ background:#c7ebd3; }}
.symbol {{ min-width:105px; font:750 14px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.symbol a {{ color:#293750; text-decoration:none; }}
.symbol a:hover {{ color:var(--accent); text-decoration:underline; }}
.company {{ min-width:175px; font-weight:650; }}
.buy-date,.quantity {{ color:var(--muted); font-size:10px; white-space:nowrap; }}
.holding-indicator {{ display:block; min-width:125px; color:#25364c; font-size:11px; font-weight:800; }}
.holding-indicator small {{ display:block; color:var(--muted); font-size:10px; font-weight:400; }}
.holding-indicator.unavailable {{ color:#a24444; }}
.speed-score {{ display:block; min-width:70px; color:#25364c; font-size:15px; font-weight:800; cursor:help; }}
.speed-score small {{ display:block; color:var(--muted); font-size:10px; font-weight:400; }}
.pnl-badge {{ display:inline-flex; margin-right:7px; padding:4px 8px; border:1px solid;
  border-radius:999px; font-size:9px; font-weight:800; white-space:nowrap; }}
.pnl-badge.profit {{ border-color:#cce8d6; color:#277947; background:#eff9f2; }}
.pnl-badge.loss {{ border-color:#f0d2d2; color:#b53d44; background:#fff3f3; }}
.pnl-badge.even,.pnl-badge.unavailable {{ border-color:#e0e5ee; color:#69758c; background:#f7f8fc; }}
.pnl-value,.invested-value {{ color:#293750; font-size:12px; white-space:nowrap; }}
.pnl-value.profit {{ color:#26814a; }} .pnl-value.loss {{ color:#c04848; }}
.quantity {{ display:block; margin-top:3px; }}
.empty {{ padding:35px; color:var(--muted); text-align:center; }}
.footer {{ margin-top:14px; color:var(--muted); font-size:10px; }}
@media(max-width:650px) {{
  .shell {{ padding:19px 13px 38px; }}
  .hero {{ align-items:flex-start; flex-direction:column; padding:23px 19px; }}
  .hero-stats {{ width:100%; justify-content:flex-start; }}
  .count {{ flex:1; text-align:left; }}
  .metrics {{ grid-template-columns:1fr; gap:8px; }}
  .holdings-heading {{ align-items:flex-start; }}
}}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="shell">
{_render_primary_navigation("portfolio")}
<section class="hero"><div><span class="eyebrow">LIVE DELIVERY HOLDINGS</span>
<h1>Your Zerodha portfolio</h1>
<p>Symbols and account values from Kite, enriched with your scanner's company and sector data.</p>
</div><div class="hero-stats">
<div class="count"><strong>{len(active_holdings):,}</strong><span>active holdings</span></div>
<div class="count balance"><strong>{balance_display}</strong><span>equity available balance</span>
<p class="balance-note">{html.escape(balance_note)}</p></div></div></section>
<div class="actions"><a class="action primary" href="/investment-review?start=1">Run 4-hour screener and review investments →</a>
<a class="action" href="/investment-review">View latest investment status</a></div>
<section class="metrics" aria-label="Portfolio summary">
<div class="metric"><span>Invested amount</span><strong>{invested_display}</strong></div>
<div class="metric"><span>Net profit / loss</span>
<strong class="{pnl_class}">{pnl_display}</strong></div>
<div class="metric"><span>Stocks in profit</span><strong>{profit_count:,}</strong></div>
</section>
<div class="holdings-heading"><div><h2>Delivery holdings</h2>
<p>Daily indicator signals for your current holdings</p></div>
<div class="legend" aria-label="Daily indicator color key">
<span><i class="down" aria-hidden="true"></i>Downtrend</span>
<span><i class="wait" aria-hidden="true"></i>Mixed / waiting</span>
<span><i class="buy" aria-hidden="true"></i>Buy</span>
<span><i class="strong" aria-hidden="true"></i>Strong buy</span>
</div></div>
<p class="note">Buy dates are not included in Zerodha's holdings response. Invested amount is
average price multiplied by active quantity. Daily indicator data may be delayed; today's
candle can change until the market closes. Row colors reflect the daily indicator, not P&amp;L.
Speed score (0–100) measures how fast the stock is rising: ATR-adjusted 10- and 20-day moves,
trend efficiency, ADX and relative volume; hover a score for details.
Status is not a sell recommendation.</p>
<div class="table-wrap"><table data-indicator-sort="portfolio" data-indicator-endpoint="/api/portfolio-indicator"><thead><tr>
<th scope="col">Symbol</th><th scope="col">Name</th><th scope="col">Sector</th>
<th scope="col">Industry</th><th scope="col">Buy date</th><th scope="col">Daily indicator</th>
<th scope="col">Speed score</th>
<th scope="col">Profit / loss</th>
<th scope="col">Invested amount</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<footer class="footer">Holdings and P&amp;L are returned by Zerodha Kite. Names, sectors and industries
are matched from the local stock master and latest scan data.</footer>
</main>
{DAILY_INDICATOR_SCRIPT}{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


@app.get("/api/portfolio-indicator")
def portfolio_indicator(symbol: str, exchange: str) -> dict[str, str]:
    """Return the latest daily indicator without blocking the holdings page."""
    if get_todays_access_token() is None:
        raise HTTPException(status_code=401, detail="Log in to Zerodha again.")
    return daily_indicator(symbol, exchange)


@app.get("/api/daily-indicator")
def daily_indicator(symbol: str, exchange: str) -> dict[str, str]:
    """Return a daily indicator without requiring a Zerodha session."""
    symbol = symbol.strip().upper()
    exchange = exchange.strip().upper()
    if exchange not in {"NSE", "BSE"} or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]*", symbol):
        raise HTTPException(status_code=422, detail="Unsupported exchange or stock symbol.")
    lookup_symbol = symbol[:-3] if exchange == "NSE" and symbol.endswith("-BE") else symbol
    try:
        from long_indicator import run_for_symbol

        result = run_for_symbol(f"{exchange}:{lookup_symbol}", timeframe="1d")
        if result.empty or "stock_status" not in result.columns:
            raise ValueError("No daily indicator data was returned.")
        status = result["stock_status"].iloc[-1]
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Insufficient data for a daily indicator.")
        as_of = pd.Timestamp(result.index[-1])
        if pd.isna(as_of):
            raise ValueError("The daily indicator has no valid data date.")
        payload = {
            "symbol": symbol, "lookup_symbol": lookup_symbol, "exchange": exchange,
            "status": status, "as_of": as_of.date().isoformat(),
        }
        try:
            speed = compute_speed_score(result.attrs.get("base_ohlcv"))
        except Exception:
            logging.exception("Could not calculate speed score for %s:%s", exchange, symbol)
            speed = None
        if speed:
            payload["speed_score"] = str(speed["score"])
            payload["speed_label"] = speed["label"]
            payload["speed_details"] = describe_speed_metrics(speed["metrics"])
        return payload
    except Exception as exc:
        logging.exception("Could not calculate daily indicator for %s:%s", exchange, symbol)
        raise HTTPException(status_code=502, detail="Daily indicator unavailable; retry later.") from exc


@app.get("/api/sector-summary")
def sector_summary_api() -> JSONResponse:
    """Expose the same monthly rankings as JSON for integrations."""
    return JSONResponse(content=build_sector_summary())


def _save_investment_fill(item: dict[str, Any], batch: dict[str, Any]) -> None:
    price = float(item["fill_price"])
    stop = float(item["stop"])
    quantity = int(item["fill_quantity"])
    trade = TradeRecordCreate(
        symbol=item["symbol"], buy_price=price, target_price=price + 2 * (price - stop),
        sector=item["sector"], industry=item["industry"], stop_loss=stop,
        investment_amount=price * quantity, buy_date=date.fromisoformat(item["fill_date"]),
        notes=(f"{item['notes']} Kite buy order: {item['order_id']}; "
               f"scan: {batch['scan_key']}; starting cash: {batch['balance']:.2f}."),
    )
    save_trade_record(trade, trade_id=f"kite-{item['order_id']}", filled_quantity=quantity)


_investment_monitor_stop = threading.Event()
_investment_monitor_thread: threading.Thread | None = None


def start_investment_monitor() -> None:
    import investment_workflow

    global _investment_monitor_thread
    if _investment_monitor_thread is not None and _investment_monitor_thread.is_alive():
        return
    _investment_monitor_stop.clear()

    def run_monitor() -> None:
        while not _investment_monitor_stop.is_set():
            try:
                investment_workflow.monitor_once(get_kite_client, _save_investment_fill)
            except Exception:
                logging.exception("Investment monitor failed; check the dashboard and Kite.")
            _investment_monitor_stop.wait(5)

    _investment_monitor_thread = threading.Thread(target=run_monitor, name="investment-monitor", daemon=True)
    _investment_monitor_thread.start()


def stop_investment_monitor() -> None:
    _investment_monitor_stop.set()
    if _investment_monitor_thread is not None:
        _investment_monitor_thread.join(timeout=10)


def _require_same_origin(request: Request) -> None:
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(status_code=403, detail="A same-origin dashboard request is required.")


class InvestmentApproval(BaseModel):
    symbols: list[str] = Field(min_length=1)
    discount: float = Field(ge=0, lt=100)


class InvestmentPreparation(BaseModel):
    scan_run_id: int = Field(ge=1)


@app.post("/api/investment/signals")
def run_investment_signals(request: Request) -> dict[str, Any]:
    import investment_workflow

    _require_same_origin(request)
    try:
        run_id, _, _ = investment_workflow.run_scan()
        return investment_workflow.scan_details(run_id)
    except Exception as exc:
        logging.exception("Could not run investment screener")
        raise HTTPException(status_code=400, detail=f"Scan failed: {exc}") from exc


@app.get("/api/investment/signals/latest")
def latest_investment_signals() -> dict[str, Any]:
    import investment_workflow

    return investment_workflow.latest_scan_details()


@app.post("/api/investment/prepare")
def prepare_investment_review(preparation: InvestmentPreparation, request: Request) -> dict[str, Any]:
    import investment_workflow

    _require_same_origin(request)
    try:
        return investment_workflow.create_review(
            get_kite_client(), fetch_stock_setup_market_data, load_application_settings(),
            load_latest_stock_classifications, load_stock_details_lookup,
            scan_run_id=preparation.scan_run_id,
        )
    except Exception as exc:
        logging.exception("Could not prepare investment review")
        raise HTTPException(status_code=400, detail=f"Could not prepare buy review: {exc}") from exc


@app.post("/api/investment/scan")
def run_investment_scan(request: Request) -> dict[str, Any]:
    import investment_workflow

    _require_same_origin(request)
    try:
        return investment_workflow.create_review(
            get_kite_client(), fetch_stock_setup_market_data, load_application_settings(),
            load_latest_stock_classifications, load_stock_details_lookup,
        )
    except Exception as exc:
        logging.exception("Could not prepare investment review")
        raise HTTPException(status_code=400, detail=f"Could not prepare review: {exc}") from exc


@app.get("/api/investment/latest")
def latest_investment_batch() -> dict[str, Any]:
    import investment_workflow

    db = investment_workflow.connect()
    try:
        row = db.execute(
            "SELECT id FROM investment_batches ORDER BY "
            "CASE WHEN state IN ('active','halted') THEN 0 ELSE 1 END, created_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    finally:
        db.close()
    return investment_workflow.get_batch(row["id"]) if row else {}


@app.get("/api/investment/{batch_id}")
def investment_batch_status(batch_id: str) -> dict[str, Any]:
    import investment_workflow

    try:
        return investment_workflow.get_batch(batch_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/investment/{batch_id}/approve")
def approve_investment_batch(
    batch_id: str, approval: InvestmentApproval, request: Request
) -> dict[str, Any]:
    import investment_workflow

    _require_same_origin(request)
    try:
        return investment_workflow.approve_batch(
            get_kite_client(), batch_id, approval.symbols, approval.discount
        )
    except Exception as exc:
        logging.exception("Could not approve investment batch")
        raise HTTPException(status_code=400, detail=f"Could not approve batch: {exc}") from exc


@app.post("/api/investment/{batch_id}/close")
def close_investment_batch(batch_id: str, request: Request) -> dict[str, Any]:
    import investment_workflow

    _require_same_origin(request)
    try:
        return investment_workflow.close_batch(batch_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/investment-review", response_class=HTMLResponse)
def investment_review_page() -> HTMLResponse:
    return HTMLResponse("""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>4-hour investment review</title>
<style>
body {font:15px/1.5 system-ui,sans-serif;background:#f4f6fb;color:#17243a;margin:0}
main {max-width:1400px;margin:auto;padding:25px} section {background:white;border-radius:12px;padding:20px;margin:15px 0}
button {background:#6558e8;color:white;border:0;border-radius:7px;padding:10px 15px;cursor:pointer}
button:disabled {opacity:.5;cursor:not-allowed} table {border-collapse:collapse;width:100%;min-width:1000px}
td,th {border-bottom:1px solid #ddd;padding:8px;text-align:left} .scroll {overflow:auto}
.warning {background:#fff3dc} .error {color:#a12727} a {color:#5549cb}
.scan-errors {background:#fff3dc;border-radius:8px;padding:12px 16px;margin-top:12px}
.scan-errors[hidden] {display:none} .scan-errors ul {margin-bottom:0}
input[type=number] {width:75px} .muted {color:#59667b}
.scan-progress {display:flex;align-items:center;gap:10px;margin-top:12px;color:#5148b5}
.scan-progress[hidden] {display:none}
.spinner {width:20px;height:20px;border:3px solid #ddd9fa;border-top-color:#6558e8;
  border-radius:50%;animation:spin 0.8s linear infinite}
@keyframes spin {to {transform:rotate(360deg)}}
@media (prefers-reduced-motion: reduce) {.spinner {animation:none}}
</style></head><body><main>
<a href="/zerodha-portfolio">← Zerodha portfolio</a><h1>4-hour investment review</h1>
<section class="warning"><strong>Real money and protection:</strong>
Approval submits real market buy orders sequentially. Prices, fees and gaps can exceed estimates;
neither the 1% estimate nor a GTT limit guarantees a maximum loss or execution.
Yahoo prices may be delayed or inaccurate; the app does not check their age.
The app and computer must stay running and connected; log in to Zerodha daily.
GTT sell authorization may be required. Check Kite if monitoring stops, a fill is partial,
or protection is uncertain. Forming 4-hour signals can change; completed fallback candles
can be up to three calendar days old.
<strong>BSE holdings, positions and orders are not checked for duplicate investments.
Check them in Kite before approving any buy.</strong></section>
<section><button id="scan">Run 4-hour screener</button>
<div id="scan-progress" class="scan-progress" role="status" hidden>
<span class="spinner" aria-hidden="true"></span><span>Scanning stocks…</span></div>
<p id="scan-message" aria-live="polite"></p>
<div id="signals" hidden><h2>BUY and STRONG BUY signals</h2>
<p id="signal-summary"></p>
<div class="scroll"><table><thead><tr><th>Symbol</th><th>Signal</th><th>Signal candle (IST)</th>
</tr></thead><tbody id="signal-items"></tbody></table></div>
<p>Signals only: holdings, account balance and buy eligibility have not been checked.</p>
<button id="prepare">Prepare buy review</button></div>
<div id="scan-errors" class="scan-errors" role="status" hidden>
<strong>Some stocks could not be scanned and are excluded from this review.</strong>
<ul id="scan-error-list"></ul></div></section>
<section><h2>Buy review and order status</h2>
<p id="message" aria-live="polite"></p><div id="summary"></div>
<p id="review-warning" class="error" hidden>This buy review is from a different scan. Prepare a new review before buying.</p>
<div class="scroll"><table><thead><tr><th>Approve</th><th>Symbol</th>
<th>Signal</th><th>Signal candle (IST)</th><th>Quote</th><th>Daily ATR</th><th>Stop</th><th>GTT sell limit</th><th>Target 2:1</th>
<th>Shares</th><th>Estimated cost</th><th>Order / GTT status</th></tr></thead>
<tbody id="items"></tbody></table></div>
<p>GTT sell-limit discount below trigger: <input id="discount" type="number" min="0"
max="99.99" step="0.1" value="2"> %</p>
<p id="total"></p><button id="approve" disabled>Confirm selected real buy orders</button>
<button id="close" hidden>Stop monitoring after manual Kite check</button>
<p class="muted">Stop and target are calculated values, not guaranteed fills. A target order is not placed.
Only a single stop-loss GTT is placed after a confirmed full buy. Results show the last observed status.</p>
</section></main>
<script>
let batch = null; let latestScan = null; let timer = null; let scanning = false; let preparing = false;
const message = document.getElementById("message");
const scanMessage = document.getElementById("scan-message");
const items = document.getElementById("items");
const approve = document.getElementById("approve");
const closeBatch = document.getElementById("close");
const scan = document.getElementById("scan");
const prepare = document.getElementById("prepare");
const scanProgress = document.getElementById("scan-progress");
const scanErrors = document.getElementById("scan-errors");
const scanErrorList = document.getElementById("scan-error-list");
const discountInput = document.getElementById("discount");
const money = x => Number(x).toLocaleString("en-IN", {minimumFractionDigits:2,maximumFractionDigits:2});
function updateTotal() {
  const selected = [...document.querySelectorAll(".selection:checked")];
  const total = selected.reduce((sum, el) => sum + Number(el.dataset.cost), 0);
  document.getElementById("total").textContent = `Selected: ${selected.length} | Estimated cost: ₹${money(total)}`;
  const differentScan = !!(latestScan && batch && batch.scan_run_id !== latestScan.id && batch.state === "review");
  document.getElementById("review-warning").hidden = !differentScan;
  approve.disabled = scanning || preparing || differentScan || !batch || batch.state !== "review" || !selected.length || total > batch.balance;
  for (const cell of document.querySelectorAll(".gtt-limit")) {
    const discount = Number(discountInput.value);
    if (!discountInput.value || discount < 0 || discount >= 100) {
      cell.textContent = "Invalid discount"; approve.disabled = true; continue;
    }
    const tick = Number(cell.dataset.tick);
    cell.textContent = money(Math.floor((Number(cell.dataset.stop) * (1 - discount / 100) + 1e-10) / tick) * tick);
  }
}
discountInput.addEventListener("input", updateTotal);
function render(data) {
  batch = data; items.replaceChildren();
  document.getElementById("summary").textContent =
    `Scan ${data.scan_key} | Price source: ${data.price_source} | Starting cash ₹${money(data.balance)} | 1% risk budget per stock ₹${money(data.balance * .01)} | Batch: ${data.state}`;
  message.textContent = data.error || (data.items.length ? "" : "No BUY or STRONG_BUY signals among successfully scanned stocks.");
  message.className = data.error ? "error" : "";
  closeBatch.hidden = !["active","halted"].includes(data.state);
  for (const item of data.items) {
    const row = document.createElement("tr"); const selectCell = document.createElement("td");
    const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.className = "selection";
    checkbox.value = item.symbol; checkbox.dataset.cost = item.price * item.quantity;
    checkbox.disabled = data.state !== "review" || item.state !== "review";
    checkbox.checked = data.state !== "review" && !!item.selected;
    checkbox.addEventListener("change", updateTotal); selectCell.append(checkbox); row.append(selectCell);
    const candle = item.candle_start && item.candle_state
      ? `${item.candle_start.replace("T", " ").slice(0, 16)} · ${item.candle_state}` : "Unavailable";
    for (const value of [item.symbol,item.signal,candle,money(item.price),money(item.atr),money(item.stop)]) {
      const cell = document.createElement("td"); cell.textContent = value; row.append(cell);
    }
    const limit = document.createElement("td");
    if (item.state === "review" && item.tick > 0) {
      limit.className = "gtt-limit"; limit.dataset.stop = item.stop; limit.dataset.tick = item.tick;
    } else if (item.tick > 0) {
      limit.textContent = money(Math.floor((item.stop * (1 - data.discount / 100) + 1e-10) / item.tick) * item.tick);
    } else { limit.textContent = "—"; }
    row.append(limit);
    const target = item.fill_price > item.stop ? item.fill_price + 2 * (item.fill_price - item.stop) : item.target;
    for (const value of [
        money(target),item.quantity,money(item.price * item.quantity),
        [item.state,item.order_id && `buy ${item.order_id}`,
         item.fill_quantity && `filled ${item.fill_quantity} @ ₹${money(item.fill_price)}`,
         item.gtt_id && `GTT ${item.gtt_id}`,item.error].filter(Boolean).join(" · ")]) {
      const cell = document.createElement("td"); cell.textContent = value; row.append(cell);
    }
    items.append(row);
  }
  updateTotal();
}
function renderSignals(data) {
  latestScan = data;
  document.getElementById("signals").hidden = false;
  document.getElementById("signal-summary").textContent =
    `Scan time: ${data.scanned_at.replace("T", " ")} | ${data.signals.length} matching stocks | ${data.state}`;
  const rows = document.getElementById("signal-items"); rows.replaceChildren();
  for (const item of data.signals) {
    const row = document.createElement("tr");
    const candle = item.candle_start && item.candle_state
      ? `${item.candle_start.replace("T", " ").slice(0, 16)} · ${item.candle_state}` : "Unavailable";
    for (const value of [item.symbol, item.status, candle]) {
      const cell = document.createElement("td"); cell.textContent = value; row.append(cell);
    }
    rows.append(row);
  }
  prepare.disabled = scanning || preparing || !data.signals.length;
  scanErrors.hidden = !data.errors.length; scanErrorList.replaceChildren();
  for (const error of data.errors) {
    const entry = document.createElement("li"); entry.textContent = `${error.symbol}: ${error.error}`;
    scanErrorList.append(entry);
  }
  updateTotal();
}
async function request(url, options) {
  const response = await fetch(url, options); const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Request failed."); return data;
}
async function refresh() {
  try {
    const data = await request(batch ? `/api/investment/${encodeURIComponent(batch.id)}` : "/api/investment/latest");
    if (data.id) render(data); else message.textContent = "No investment review yet.";
  } catch (error) { message.textContent = error.message; message.className = "error"; }
}
scan.addEventListener("click", async () => {
  scanning = true; scanProgress.hidden = false; scan.disabled = true; prepare.disabled = true;
  updateTotal();
  scanMessage.className = "";
  scanMessage.textContent = "Scanning stocks. This may take several minutes; no orders will be placed.";
  try {
    const data = await request("/api/investment/signals", {method:"POST"}); renderSignals(data);
    scanMessage.textContent = data.signals.length ? "Scan complete." : "No BUY or STRONG BUY signals among successfully scanned stocks.";
    history.replaceState(null, "", "/investment-review");
  } catch (error) {
    scanMessage.textContent = `${error.message}${latestScan ? " The previous scan is still displayed below." : ""}`;
    scanMessage.className = "error";
  }
  finally {
    scanning = false; scanProgress.hidden = true; scan.disabled = false;
    prepare.disabled = preparing || !latestScan || !latestScan.signals.length;
    updateTotal();
  }
});
prepare.addEventListener("click", async () => {
  if (!latestScan) return;
  preparing = true; prepare.disabled = true; scan.disabled = true;
  updateTotal();
  scanMessage.className = ""; scanMessage.textContent = "Preparing buy review; no orders will be placed.";
  try {
    const data = await request("/api/investment/prepare", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({scan_run_id:latestScan.id})
    });
    render(data); scanMessage.textContent = "Buy review ready. Review and confirm separately to place orders.";
  } catch (error) {
    scanMessage.textContent = `${error.message} Scan signals remain available above; no orders were placed.`;
    scanMessage.className = "error";
  } finally {
    preparing = false; scan.disabled = false; prepare.disabled = !latestScan.signals.length;
    updateTotal();
  }
});
approve.addEventListener("click", async () => {
  const symbols = [...document.querySelectorAll(".selection:checked")].map(el => el.value);
  if (!confirm(`Submit real buy orders for ${symbols.join(", ")}? Market prices can change. BSE holdings, positions and orders are not checked for duplicates; check Kite first.`)) return;
  approve.disabled = true;
  try {
    const data = await request(`/api/investment/${encodeURIComponent(batch.id)}/approve`, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({symbols,discount:Number(document.getElementById("discount").value)})
    }); render(data);
  } catch (error) { message.textContent = error.message; message.className = "error"; updateTotal(); }
});
closeBatch.addEventListener("click", async () => {
  if (!confirm("Have you checked every buy and GTT in Kite and taken responsibility for any pending or unprotected shares? This stops monitoring and does not cancel broker orders.")) return;
  closeBatch.disabled = true;
  try { render(await request(`/api/investment/${encodeURIComponent(batch.id)}/close`, {method:"POST"})); }
  catch (error) { message.textContent = error.message; message.className = "error"; }
  finally { closeBatch.disabled = false; }
});
async function loadLatestSignals() {
  try {
    const data = await request("/api/investment/signals/latest");
    if (data.id && !scanning && !latestScan) renderSignals(data);
  } catch (error) { scanMessage.textContent = error.message; scanMessage.className = "error"; }
}
refresh();
if (new URLSearchParams(location.search).get("start") === "1") scan.click(); else loadLatestSignals();
timer = setInterval(() => { if (!scanning && batch && batch.state === "active") refresh(); }, 5000);
</script></body></html>""")


def _render_tradebook_row(trade: dict[str, Any]) -> str:
    """Render one planned position, its exit fills, and its chart screenshot."""
    symbol = str(trade["symbol"])
    trade_id = str(trade["trade_id"])
    escaped_trade_id = html.escape(trade_id, quote=True)
    screenshot = str(trade.get("screenshot") or "")
    screenshot_url = f"/tradebook-images/{quote(screenshot, safe='')}"
    screenshot_action = (
        f"<a class='screenshot-link' href='{screenshot_url}' target='_blank' "
        "rel='noopener noreferrer' "
        f"aria-label='View {html.escape(symbol, quote=True)} TradingView screenshot'>"
        f"<img src='{screenshot_url}' alt='TradingView setup for "
        f"{html.escape(symbol, quote=True)}' loading='lazy'>"
        "<span>Chart setup</span></a>"
        if screenshot else (
            f"<form class='trade-screenshot-form' data-trade-id='{escaped_trade_id}'>"
            f"<a class='chart-open-button' href='https://www.tradingview.com/chart/?symbol={quote(f'NSE:{symbol}', safe='')}' "
            "target='_blank' rel='noopener noreferrer'>Open NSE chart on TradingView</a> "
            "<button class='capture-chart-button' type='button'>Capture chart</button>"
            "<small>Set up the chart, return here, and select its tab or window to capture.</small>"
            "<label>Or upload a screenshot "
            "<input name='screenshot' type='file' accept='image/png,image/jpeg,image/webp' required>"
            "</label><button type='submit'>Add screenshot</button> "
            "<span class='screenshot-status' aria-live='polite'></span></form>"
        )
    )
    ratio = float(trade["risk_reward_ratio"])
    target_price = trade.get("target_price")
    target_display = (
        f"₹{float(target_price):,.2f}" if target_price is not None else "—"
    )
    exit_price = trade.get("exit_price")
    is_closed = bool(trade.get("is_closed", exit_price is not None))
    actual_buy_price = trade.get("actual_buy_price")
    quantity = trade.get("quantity")
    exited_quantity = int(trade.get("exited_quantity") or 0)
    remaining_quantity = trade.get("remaining_quantity")
    is_partial = not is_closed and exited_quantity > 0
    status_text = "CLOSED" if is_closed else "PARTIAL" if is_partial else "OPEN"
    status_class = "closed" if is_closed else "partial" if is_partial else "open"
    status_cell = f"<span class='trade-status {status_class}'>{status_text}</span>"
    exit_date = trade.get("exit_date")
    realized_pnl = trade.get("realized_pnl")
    return_percent = trade.get("return_percent")
    exits = trade.get("exits") or []
    pnl_class = (
        "profit"
        if realized_pnl is not None and float(realized_pnl) > 0
        else "loss"
        if realized_pnl is not None and float(realized_pnl) < 0
        else "even"
    )
    if realized_pnl is None:
        pnl_display = "—"
    elif float(realized_pnl) > 0:
        pnl_display = f"+₹{float(realized_pnl):,.2f}"
    elif float(realized_pnl) < 0:
        pnl_display = f"-₹{abs(float(realized_pnl)):,.2f}"
    else:
        pnl_display = "₹0.00"
    return_display = (
        f"{'+' if float(return_percent) > 0 else ''}{float(return_percent):.2f}%"
        if return_percent is not None
        else "—"
    )
    position_fields = (
        "<label>Actual average buy (₹)"
        "<input name='actual_buy_price' type='number' min='0.01' step='0.01' "
        "placeholder='Actual fill' required></label>"
        "<label>Total shares bought"
        "<input name='position_quantity' type='number' min='1' step='1' "
        "placeholder='Whole shares' required></label>"
        if actual_buy_price is None or quantity is None
        else ""
    )
    close_action = (
        "<span class='trade-status closed'>All shares exited</span>"
        if is_closed
        else (
            "<details class='close-trade-details'><summary>"
            f"{'Add another exit' if is_partial else 'Record first exit'}</summary>"
            "<form class='trade-exit-form' "
            f"data-trade-id='{escaped_trade_id}'>"
            f"{position_fields}"
            "<label>Shares sold this time"
            "<input name='exit_quantity' type='number' min='1' step='1' "
            f"max='{remaining_quantity or ''}' placeholder='Exit quantity' required></label>"
            "<label>Sell price (₹)"
            "<input name='exit_price' type='number' min='0.01' step='0.01' "
            "placeholder='Exit fill' required></label>"
            "<label>Exit date"
            f"<input name='exit_date' type='date' value='{date.today().isoformat()}' "
            "required></label>"
            "<label class='exit-notes-field'>Notes for this exit"
            "<textarea name='notes' maxlength='4000' rows='3' "
            "placeholder='Why are you exiting? Did it follow the plan?'></textarea></label>"
            "<button class='close-save-button' type='submit'>Save exit fill</button>"
            "<span class='close-status' aria-live='polite'></span>"
            "</form></details>"
        )
    )
    actual_buy_display = (
        f"₹{float(actual_buy_price):,.2f}"
        if actual_buy_price is not None
        else "—"
    )
    quantity_display = f"{quantity:,.0f}" if quantity is not None else "—"
    exited_display = f"{exited_quantity:,.0f}"
    remaining_display = (
        f"{int(remaining_quantity):,}" if remaining_quantity is not None else "—"
    )
    exit_display = f"₹{float(exit_price):,.2f}" if exit_price is not None else "—"
    plan_result = html.escape(str(trade.get("plan_result") or "—"))
    notes = html.escape(str(trade.get("notes") or ""))
    notes_display = (
        notes or "<span class='empty-note'>No entry notes recorded.</span>"
    )
    def render_exit_note(exit_entry: dict[str, Any]) -> str:
        exit_note = html.escape(str(exit_entry.get("notes") or ""))
        exit_note_display = (
            exit_note or "<span class='empty-note'>No note recorded for this exit.</span>"
        )
        return (
            "<article class='exit-note'><header><strong>"
            f"{int(exit_entry['quantity']):,} shares · "
            f"₹{float(exit_entry['exit_price']):,.2f}</strong>"
            f"<span>{html.escape(str(exit_entry['exit_date']))} · "
            f"{html.escape(str(exit_entry['plan_result'] or '—'))}</span>"
            f"</header><p>{exit_note_display}</p></article>"
        )

    exit_notes = "".join(render_exit_note(exit_entry) for exit_entry in exits)
    exit_notes_display = (
        exit_notes or "<p class='empty-note'>No exits recorded yet.</p>"
    )
    plan_metrics = "".join(
        (
            f"<div class='trade-metric'><span>{label}</span>"
            f"<strong>{value}</strong></div>"
        )
        for label, value in (
            ("Planned buy", f"₹{float(trade['buy_price']):,.2f}"),
            ("Target", target_display),
            ("Stop loss", f"₹{float(trade['stop_loss']):,.2f}"),
            ("Risk : reward", f"<span class='rr-pill'>1 : {ratio:g}</span>"),
            (
                "Planned capital",
                f"₹{float(trade['investment_amount']):,.2f}",
            ),
            ("Planned date", html.escape(str(trade["buy_date"]))),
            ("Sector", html.escape(str(trade["sector"]))),
            ("Industry", html.escape(str(trade["industry"]))),
        )
    )
    result_metrics = "".join(
        (
            f"<div class='trade-metric'><span>{label}</span>"
            f"<strong class='{value_class}'>{value}</strong></div>"
        )
        for label, value, value_class in (
            ("Actual buy", actual_buy_display, ""),
            ("Shares bought", quantity_display, ""),
            ("Shares exited", exited_display, ""),
            ("Shares remaining", remaining_display, ""),
            ("Average exit", exit_display, ""),
            ("Latest exit date", html.escape(str(exit_date or "—")), ""),
            ("Realized P&amp;L", pnl_display, f"realized-pnl {pnl_class}"),
            ("Return", return_display, f"realized-return {pnl_class}"),
            ("Plan comparison", plan_result, "plan-result"),
        )
    )
    return (
        "<article class='trade-card'>"
        "<header class='trade-card-header'><div class='trade-identity'>"
        f"<div class='trade-symbol'>{_render_tradingview_link(symbol, 'trade-symbol-link')}</div>"
        "</div><div class='trade-card-tools'>"
        f"{status_cell}"
        f"{screenshot_action}</div></header>"
        "<div class='trade-card-phases'><section class='trade-phase'><header class='phase-heading'>"
        "<h3>Trade plan</h3><span>ENTRY SETUP</span></header>"
        f"<div class='trade-metrics-grid plan-grid'>{plan_metrics}</div></section>"
        "<section class='trade-phase outcome-phase'><header class='phase-heading'>"
        "<h3>Exit &amp; outcome</h3><span>"
        f"{'FULLY EXITED' if is_closed else 'PARTIAL EXITS' if is_partial else 'AWAITING EXIT'}</span></header>"
        f"<div class='trade-metrics-grid result-grid'>{result_metrics}</div></section></div>"
        "<section class='trade-notes-grid' aria-label='Entry and exit notes'>"
        "<div class='notes-panel entry-notes-panel'><h3>Entry notes</h3>"
        f"<p>{notes_display}</p></div>"
        "<div class='notes-panel exit-notes-panel'><h3>Exit notes</h3>"
        f"{exit_notes_display}</div></section>"
        f"<div class='trade-card-action'>{close_action}</div>"
        "</article>"
    )


@app.get("/tradebook", response_class=HTMLResponse)
def tradebook_page() -> HTMLResponse:
    """Show the trade-planning form and saved trade records."""
    try:
        trades = load_tradebook()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read the tradebook: {exc}"
        ) from exc

    planned_capital = sum(float(trade["investment_amount"]) for trade in trades)
    open_trade_count = sum(
        not trade.get("is_closed", trade.get("exit_price") is not None)
        for trade in trades
    )
    closed_trade_pnl = sum(
        float(trade["realized_pnl"])
        for trade in trades
        if trade.get("realized_pnl") is not None
    )
    realized_pnl_class = (
        "profit" if closed_trade_pnl > 0 else "loss" if closed_trade_pnl < 0 else "even"
    )
    if closed_trade_pnl > 0:
        realized_pnl_display = f"+₹{closed_trade_pnl:,.2f}"
    elif closed_trade_pnl < 0:
        realized_pnl_display = f"-₹{abs(closed_trade_pnl):,.2f}"
    else:
        realized_pnl_display = "₹0.00"
    trade_rows = "".join(_render_tradebook_row(trade) for trade in trades)
    empty_state = (
        "<div class='empty-state'><strong>No trades recorded yet</strong>"
        "<span>Your journal is ready. Save a setup above to add your first trade.</span>"
        "</div>"
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Tradebook | Stock Scanner</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --accent:#6558e8; --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.trade-shell {{ width:100%; max-width:1920px; margin:auto;
  padding:30px clamp(16px,3vw,44px) 60px; }}
.trade-topbar {{ display:flex; justify-content:space-between; align-items:center;
  gap:16px; }}
.trade-brand {{ display:flex; align-items:center; gap:11px; font-size:13px;
  font-weight:800; letter-spacing:.3px; }}
.brand-mark {{ width:36px; height:36px; display:grid; place-items:center;
  border-radius:11px; background:var(--ink); color:var(--mint); font-weight:900; }}
.back-link {{ color:#5f58c2; font-size:12px; font-weight:750; text-decoration:none; }}
.trade-hero {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:24px; margin:24px 0 18px; padding:32px clamp(22px,4vw,40px); border-radius:20px;
  color:white; background:radial-gradient(ellipse at 87% 14%,#414b82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 8px; font-size:clamp(28px,4vw,40px); line-height:1.15;
  letter-spacing:-1.3px; }}
.trade-hero p {{ max-width:760px; margin:0; color:#c5ccdd; }}
.hero-note {{ margin-top:9px !important; color:#aab4ca !important; font-size:12px; }}
.hero-stat {{ min-width:155px; padding:15px 20px; border:1px solid #ffffff24;
  border-radius:13px; background:#ffffff0b; text-align:center; }}
.hero-stat strong {{ display:block; color:var(--mint); font-size:27px; line-height:1.1; }}
.hero-stat span {{ color:#c5ccdd; font-size:11px; }}
.form-card {{ padding:22px; border:1px solid var(--line); border-radius:17px;
  background:white; box-shadow:0 6px 20px #25334b09; }}
.section-heading {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:12px; margin-bottom:16px; }}
.section-heading h2 {{ margin:0; font-size:18px; letter-spacing:-.3px; }}
.section-heading p {{ margin:3px 0 0; color:var(--muted); font-size:12px; }}
.section-kicker {{ color:#7e87a0; font-size:10px; font-weight:800; letter-spacing:.9px; }}
.trade-form {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:13px; }}
.field {{ display:flex; flex-direction:column; gap:5px; min-width:0; }}
.field label {{ color:#526078; font-size:11px; font-weight:750; }}
.field input,.field textarea {{ width:100%; min-height:42px; padding:9px 11px; border:1px solid #dfe4ed;
  border-radius:9px; outline:none; color:var(--ink); background:#fcfdff; font:inherit;
  font-size:13px; }}
.field textarea {{ min-height:105px; resize:vertical; line-height:1.5; }}
.field input:focus,.field textarea:focus {{ border-color:#9289ed; box-shadow:0 0 0 3px #7569ed1c; }}
.field small {{ color:#8992a6; font-size:10px; }}
.field-wide {{ grid-column:span 2; }}
.file-input {{ padding:6px !important; }}
.form-actions {{ display:flex; align-items:center; gap:12px; grid-column:1/-1;
  margin-top:3px; }}
.save-button {{ min-height:42px; padding:0 18px; border:0; border-radius:9px;
  color:#18243a; background:var(--mint); font:inherit; font-size:12px;
  font-weight:850; cursor:pointer; }}
.save-button:hover {{ background:#b9ea59; }}
.save-button:disabled {{ cursor:wait; opacity:.65; }}
.form-status {{ color:#32734a; font-size:12px; }}
.form-status.error {{ color:#b33d45; }}
.journal-section {{ margin-top:24px; }}
.journal-heading {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:14px; margin-bottom:12px; }}
.journal-heading h2 {{ margin:0; font-size:19px; }}
.journal-heading p {{ margin:4px 0 0; color:var(--muted); font-size:12px; }}
.record-count {{ padding:5px 9px; border-radius:999px; color:#5148b5;
  background:#f0efff; font-size:10px; font-weight:800; white-space:nowrap; }}
.trade-list {{ display:grid; gap:13px; }}
.trade-card {{ min-width:0; padding:18px 20px; border:1px solid #dce2ed;
  border-radius:16px; background:#e9edf4; box-shadow:0 6px 20px #25334b12; }}
.trade-list>.trade-card:nth-child(even) {{ border-color:#d4deeb; background:#e1e8f2; }}
.trade-card-header {{ display:flex; justify-content:space-between; align-items:center;
  gap:18px; padding-bottom:14px; border-bottom:1px solid #edf0f5; }}
.trade-identity {{ display:flex; align-items:center; flex-wrap:wrap; gap:14px; min-width:0; }}
.trade-symbol {{ color:#25334b; font:750 14px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.trade-symbol-link {{ color:inherit; text-decoration:none; }}
.trade-symbol-link:hover {{ color:#5549cb; text-decoration:underline; }}
.trade-symbol .copy-symbol-button {{ vertical-align:middle; }}
.trade-symbol .copy-symbol-status {{ color:#237a46; }}
.trade-card-tools {{ display:flex; align-items:center; flex-wrap:wrap; gap:13px; flex:none; min-width:0; }}
.screenshot-link {{ display:flex; align-items:center; gap:8px; color:#5f58c2;
  font-size:10px; font-weight:750; text-decoration:none; }}
.screenshot-link img {{ width:68px; height:45px; object-fit:cover;
  border:1px solid #dce2ed; border-radius:7px; background:#f4f6fb; }}
.screenshot-link:hover img {{ border-color:#9289ed; }}
.trade-screenshot-form {{ display:grid; gap:5px; width:min(100%,370px); min-width:0;
  color:#526078; font-size:11px; }}
.trade-screenshot-form small {{ color:#65728a; }}
.trade-screenshot-form button,.chart-open-button {{ padding:6px 9px; border:1px solid #d8d4f7;
  border-radius:7px; color:#5148b5; background:#f8f7ff; font:inherit; font-weight:750;
  cursor:pointer; text-align:center; text-decoration:none; }}
.trade-screenshot-form button:disabled {{ opacity:.6; cursor:wait; }}
.trade-screenshot-form input {{ max-width:100%; }}
.screenshot-status {{ color:#9a3434; overflow-wrap:anywhere; }}
.trade-card-phases {{ display:grid; grid-template-columns:minmax(0,1.08fr) minmax(0,.92fr);
  gap:13px; margin-top:13px; align-items:stretch; }}
.trade-phase {{ min-width:0; padding:15px; border:1px solid #d3e0f3;
  border-radius:12px; background:#edf4ff; }}
.outcome-phase {{ border-color:#d0e6d7; background:#edf8f0; }}
.phase-heading {{ display:flex; align-items:center; gap:9px; margin-bottom:8px; }}
.phase-heading h3 {{ margin:0; color:#293750; font-size:14px; font-weight:850; }}
.phase-heading span {{ color:#8992a6; font-size:9px; font-weight:850; letter-spacing:1px; }}
.trade-metrics-grid {{ display:grid; gap:8px; }}
.plan-grid,.result-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
.trade-metric {{ min-width:0; padding:12px 13px; border:1px solid #edf0f5;
  border-radius:9px; background:white; }}
.trade-metric>span {{ display:block; margin-bottom:4px; color:#7c879c;
  font-size:10px; font-weight:750; }}
.trade-metric>strong {{ display:block; overflow-wrap:anywhere; color:#293750;
  font-size:clamp(14px,1vw,17px); line-height:1.3; }}
.trade-metric .rr-pill {{ display:inline-flex; font-size:10px; }}
.trade-notes-grid {{ display:grid;
  grid-template-columns:minmax(0,1.08fr) minmax(0,.92fr); gap:13px; margin-top:13px; }}
.notes-panel {{ min-width:0; padding:14px; border:1px solid #dce5f1;
  border-radius:11px; background:#f2f6fc; }}
.notes-panel h3 {{ margin:0 0 8px; color:#293750; font-size:13px; }}
.notes-panel p {{ margin:0; color:#34425a; font-size:13px; line-height:1.65;
  overflow-wrap:anywhere; white-space:pre-wrap; }}
.entry-notes-panel {{ border-color:#d3e0f3; background:#edf4ff; }}
.exit-notes-panel {{ border-color:#d0e6d7; background:#edf8f0; }}
.exit-notes-panel>p {{ color:#8992a6; font-style:italic; }}
.exit-note {{ margin-top:8px; padding:10px; border:1px solid #dce9df;
  border-radius:8px; background:#fff; }}
.exit-note:first-of-type {{ margin-top:0; }}
.exit-note header {{ display:flex; justify-content:space-between; gap:8px; }}
.exit-note header strong {{ color:#34425a; font-size:11px; }}
.exit-note header span {{ color:#738097; font-size:10px; text-align:right; }}
.exit-note p {{ margin-top:6px; font-size:12px; }}
.empty-note {{ color:#8992a6; font-style:italic; }}
.trade-card-action {{ margin-top:11px; }}
.rr-output {{ min-height:18px; color:#32734a; font-size:12px; font-weight:800; }}
.rr-output.invalid {{ color:#b33d45; }}
.rr-pill {{ display:inline-block; padding:4px 8px; border:1px solid #d9e8d8;
  border-radius:999px; color:#32734a; background:#f1faf4; font-weight:800; }}
.trade-status {{ display:inline-block; padding:5px 8px; border-radius:999px;
  font-size:9px; font-weight:850; letter-spacing:.4px; white-space:nowrap; }}
.trade-status.open {{ color:#735419; background:#fff5da; }}
.trade-status.partial {{ color:#8a5511; background:#ffedd1; }}
.trade-status.closed {{ color:#32734a; background:#e9f7ed; }}
.trade-metric .realized-pnl,.trade-metric .realized-return {{ font-weight:850; }}
.profit {{ color:#287545 !important; }}
.loss {{ color:#b33d45 !important; }}
.even {{ color:#65728a !important; }}
.hero-stat strong.profit {{ color:#a0e9b5 !important; }}
.hero-stat strong.loss {{ color:#ffb0b0 !important; }}
.hero-stat strong.even {{ color:var(--mint) !important; }}
.plan-result {{ color:#5f58c2 !important; font-size:10px !important; }}
.close-trade-details {{ min-width:105px; }}
.close-trade-details summary {{ padding:6px 8px; border:1px solid #d8d4f7;
  border-radius:7px; color:#5148b5; background:#f8f7ff; cursor:pointer;
  font-size:10px; font-weight:800; list-style:none; text-align:center; }}
.close-trade-details summary::-webkit-details-marker {{ display:none; }}
.trade-exit-form {{ display:grid; grid-template-columns:repeat(2,minmax(120px,1fr));
  gap:8px; width:min(100%,760px); margin-top:8px; padding:11px;
  border:1px solid #e3e6ef; border-radius:10px; background:white;
  box-shadow:0 6px 18px #25334b12; }}
.trade-exit-form label {{ display:grid; gap:4px; color:#526078;
  font-size:9px; font-weight:750; }}
.trade-exit-form input,.trade-exit-form textarea {{ width:100%; min-height:34px; padding:6px 7px;
  border:1px solid #dfe4ed; border-radius:7px; font:inherit; font-size:11px; }}
.trade-exit-form textarea {{ resize:vertical; line-height:1.5; }}
.trade-exit-form .exit-notes-field {{ grid-column:1/-1; }}
.close-save-button {{ min-height:34px; border:0; border-radius:7px;
  color:#18243a; background:var(--mint); font:inherit; font-size:10px;
  font-weight:850; cursor:pointer; }}
.close-status {{ grid-column:1/-1; color:#32734a; font-size:10px; }}
.close-status.error {{ color:#b33d45; }}
.close-save-button:disabled {{ cursor:wait; opacity:.65; }}
.empty-state {{ display:flex; flex-direction:column; align-items:center; gap:5px;
  padding:35px; border:1px dashed #d9deea; border-radius:13px; color:#8992a6;
  background:white; text-align:center; }}
.empty-state strong {{ color:#39465f; font-size:14px; }}
.trade-footer {{ margin-top:14px; color:#8b95a8; font-size:10px; }}
@media(max-width:850px) {{ .trade-form {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
@media(max-width:1100px) {{
  .trade-card-phases,.trade-notes-grid {{ grid-template-columns:1fr; }}
  .plan-grid,.result-grid {{ grid-template-columns:repeat(4,minmax(0,1fr)); }}
}}
@media(max-width:600px) {{
  .trade-shell {{ padding:19px 13px 40px; }}
  .trade-topbar {{ align-items:flex-start; }}
  .trade-hero {{ align-items:flex-start; flex-direction:column; padding:23px 20px; }}
  .hero-stat {{ width:100%; text-align:left; }}
  .form-card {{ padding:16px 13px; }}
  .trade-form {{ grid-template-columns:1fr; }}
  .field-wide {{ grid-column:auto; }}
  .form-actions {{ align-items:flex-start; flex-direction:column; }}
  .save-button {{ width:100%; }}
  .journal-heading {{ align-items:flex-start; flex-direction:column; }}
  .trade-card {{ padding:14px 12px; }}
  .trade-card-header {{ align-items:flex-start; flex-direction:column; gap:10px; }}
  .trade-card-tools {{ width:100%; justify-content:space-between; }}
  .trade-identity {{ align-items:flex-start; flex-direction:column; gap:8px; }}
  .plan-grid,.result-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
  .trade-phase,.notes-panel {{ padding:11px; }}
  .trade-notes-grid {{ grid-template-columns:1fr; }}
  .trade-exit-form {{ width:100%; }}
}}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="trade-shell">
{_render_primary_navigation("tradebook")}
<section class="trade-hero"><div><span class="eyebrow">PLAN IT. RECORD IT. REVIEW IT.</span>
<h1>Your trade journal</h1>
<p>Capture the setup and your TradingView chart before you place a trade.
Every record is saved in your local ticker master workbook.</p>
<p class="hero-note">This is a planning and bookkeeping tool; it does not place orders.</p>
</div><div class="hero-stat"><strong>{len(trades):,}</strong><span>saved trade records</span>
<strong style="margin-top:11px">₹{planned_capital:,.0f}</strong>
<span>total planned capital</span><strong style="margin-top:11px"
class="{realized_pnl_class}">{realized_pnl_display}</strong>
<span>realized P&amp;L · pre-fees</span></div></section>
<section class="form-card" aria-labelledby="new-trade-heading">
<div class="section-heading"><div><h2 id="new-trade-heading">Record a trade setup</h2>
<p>Required details are saved to the Tradebook worksheet.</p></div>
<span class="section-kicker">NEW ENTRY</span></div>
<form id="trade-form" class="trade-form">
<div class="field"><label for="symbol">Stock symbol</label>
<input id="symbol" name="symbol" maxlength="40" placeholder="e.g. RELIANCE" required></div>
<div class="field"><label for="buy-price">Planned buy price (₹)</label>
<input id="buy-price" name="buy_price" type="number" min="0.01" step="any"
placeholder="0.00" required></div>
<div class="field"><label for="target-price">Target price (₹)</label>
<input id="target-price" name="target_price" type="number" min="0.01" step="any"
placeholder="0.00" required></div>
<div class="field"><label for="sector">Sector</label>
<input id="sector" name="sector" maxlength="120" placeholder="e.g. Energy" required></div>
<div class="field"><label for="industry">Industry</label>
<input id="industry" name="industry" maxlength="120" placeholder="e.g. Oil &amp; Gas"
required></div>
<div class="field"><label for="stop-loss">Stop loss (₹)</label>
<input id="stop-loss" name="stop_loss" type="number" min="0.01" step="any"
placeholder="0.00" required></div>
<div class="field"><label for="risk-reward-display">Risk : reward</label>
<output id="risk-reward-display" class="rr-output">Enter buy, stop and target.</output>
<small>Calculated as (target − buy) ÷ (buy − stop loss).</small></div>
<div class="field"><label id="investment-label" for="investment-amount">Planned investment (₹)</label>
<input id="investment-amount" name="investment_amount" type="number" min="0.01"
step="any" placeholder="Amount to deploy" required></div>
<div class="field"><label for="buy-date">Buy date</label>
<input id="buy-date" name="buy_date" type="date" value="{date.today().isoformat()}"
required></div>
<div class="field field-wide"><label for="screenshot">TradingView screenshot</label>
<input id="screenshot" name="screenshot" class="file-input" type="file"
accept="image/png,image/jpeg,image/webp">
<small>Optional; add later if needed. PNG, JPEG or WebP; maximum 8 MB.</small></div>
<div class="field field-wide"><label for="notes">Entry notes</label>
<textarea id="notes" name="notes" maxlength="4000"
placeholder="Write your reasons for the trade and any relevant market context."></textarea>
<small id="notes-help">Optional · maximum 4,000 characters.</small></div>
<div class="form-actions"><button class="save-button" type="submit">Save trade setup</button>
<span id="form-status" class="form-status" aria-live="polite"></span></div>
</form></section>
<section class="journal-section" aria-labelledby="trade-records-heading">
<header class="journal-heading"><div><h2 id="trade-records-heading">Trade journal</h2>
<p>{open_trade_count} open positions · add multiple exit fills for partial sells.
Remaining shares and cumulative P&amp;L update automatically; a position closes when
all shares are sold.</p></div>
<span class="record-count">{len(trades)} RECORD{'S' if len(trades) != 1 else ''}</span>
</header><div class="trade-list">{trade_rows or empty_state}</div></section>
<footer class="trade-footer">Each exit fill is compared with the planned target and stop;
the journal does not track the price path between fills. Realized P&amp;L excludes
brokerage, taxes, and other fees. Keep a backup of the Tradebook worksheet and
tradebook_images folder together.</footer>
</main>
<script>
const tradeForm = document.getElementById("trade-form");
const formStatus = document.getElementById("form-status");
const saveButton = tradeForm.querySelector(".save-button");
const buyPriceInput = document.getElementById("buy-price");
const targetPriceInput = document.getElementById("target-price");
const stopLossInput = document.getElementById("stop-loss");
const riskRewardOutput = document.getElementById("risk-reward-display");
const tradeSetupParams = new URLSearchParams(window.location.search);
const fromSetupPurchase = tradeSetupParams.get("from_setup") === "1";
const updateRiskReward = () => {{
  const buyPrice = Number(buyPriceInput.value);
  const targetPrice = Number(targetPriceInput.value);
  const stopLoss = Number(stopLossInput.value);
  riskRewardOutput.classList.remove("invalid");
  if (!buyPrice || !targetPrice || !stopLoss) {{
    riskRewardOutput.textContent = "Enter buy, stop and target.";
    return;
  }}
  if (!(stopLoss < buyPrice && buyPrice < targetPrice)) {{
    riskRewardOutput.textContent = "For a long trade: stop < buy < target.";
    riskRewardOutput.classList.add("invalid");
    return;
  }}
  const rewardMultiple = (targetPrice - buyPrice) / (buyPrice - stopLoss);
  riskRewardOutput.textContent = Number.isFinite(rewardMultiple)
    ? `1 : ${{rewardMultiple.toFixed(2)}}`
    : "R:R cannot be calculated.";
}};
[buyPriceInput, targetPriceInput, stopLossInput].forEach(input => {{
  input.addEventListener("input", updateRiskReward);
}});
if (fromSetupPurchase) {{
  for (const [fieldId, parameter] of [
    ["symbol", "symbol"],
    ["buy-price", "buy_price"],
    ["target-price", "target_price"],
    ["sector", "sector"],
    ["industry", "industry"],
    ["stop-loss", "stop_loss"],
    ["investment-amount", "investment_amount"],
    ["buy-date", "buy_date"]
  ]) {{
    const value = tradeSetupParams.get(parameter);
    if (value !== null && value !== "") {{
      document.getElementById(fieldId).value = value;
    }}
  }}
  document.querySelector("label[for='buy-price']").textContent = "Buy price (₹)";
  document.getElementById("investment-label").textContent = "Amount invested (₹)";
  document.getElementById("new-trade-heading").textContent = "Complete purchase record";
  document.querySelector("label[for='notes']").textContent = "Entry notes (required)";
  document.getElementById("notes").required = true;
  document.getElementById("notes-help").textContent =
    "Required for a purchase from a saved setup · maximum 4,000 characters.";
  saveButton.textContent = "Save purchase to tradebook";
  formStatus.textContent =
    "Setup details are prefilled. Confirm sector and industry, and add entry notes. A screenshot can be attached now or later.";
  updateRiskReward();
}}
const imageToBase64 = file => new Promise((resolve, reject) => {{
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
  reader.onerror = () => reject(new Error("Could not read the screenshot file."));
  reader.readAsDataURL(file);
}});
async function saveTradeScreenshot(form, file) {{
  if (!file || file.size > 8 * 1024 * 1024) {{
    throw new Error("Choose a screenshot no larger than 8 MB.");
  }}
  const response = await fetch(
    `/api/tradebook/${{encodeURIComponent(form.dataset.tradeId)}}/screenshot`,
    {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{screenshot_base64: await imageToBase64(file)}})
    }}
  );
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "Could not save screenshot.");
  window.location.reload();
}}
for (const form of document.querySelectorAll(".trade-screenshot-form")) {{
  const status = form.querySelector(".screenshot-status");
  const button = form.querySelector("button[type='submit']");
  const capture = form.querySelector(".capture-chart-button");
  function setBusy(busy) {{ button.disabled = busy; capture.disabled = busy; }}
  form.addEventListener("submit", async event => {{
    event.preventDefault();
    const file = form.elements.screenshot.files[0];
    setBusy(true);
    status.textContent = "Saving screenshot...";
    try {{
      await saveTradeScreenshot(form, file);
    }} catch (error) {{
      status.textContent = error.message || "Could not save screenshot.";
      setBusy(false);
    }}
  }});
  capture.addEventListener("click", async () => {{
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {{
      status.textContent = "Tab capture is not supported in this browser; upload a screenshot instead.";
      return;
    }}
    let stream;
    setBusy(true);
    status.textContent = "Select the TradingView chart tab or window.";
    try {{
      stream = await navigator.mediaDevices.getDisplayMedia({{video: true, audio: false}});
      const video = document.createElement("video");
      video.muted = true;
      video.playsInline = true;
      video.srcObject = stream;
      await new Promise((resolve, reject) => {{
        const timer = setTimeout(() => reject(new Error("No chart frame arrived; please try again.")), 10000);
        video.play().then(
          () => {{ clearTimeout(timer); resolve(); }},
          error => {{ clearTimeout(timer); reject(error); }}
        );
      }});
      if (!video.videoWidth || !video.videoHeight) throw new Error("No chart frame was available.");
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Could not capture the selected window.");
      context.drawImage(video, 0, 0);
      stream.getTracks().forEach(track => track.stop());
      stream = null;
      video.srcObject = null;
      const image = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
      if (!image) throw new Error("Could not create the screenshot.");
      status.textContent = "Saving captured screenshot...";
      await saveTradeScreenshot(form, image);
    }} catch (error) {{
      status.textContent = error.name === "NotAllowedError"
        ? "Capture cancelled. Select the TradingView tab or upload a screenshot."
        : (error.message || "Could not capture screenshot.");
      setBusy(false);
    }} finally {{
      if (stream) stream.getTracks().forEach(track => track.stop());
    }}
  }});
}}
for (const form of document.querySelectorAll(".trade-exit-form")) {{
  form.addEventListener("submit", async event => {{
    event.preventDefault();
    const status = form.querySelector(".close-status");
    const button = form.querySelector(".close-save-button");
    status.classList.remove("error");
    status.textContent = "Saving exit fill...";
    button.disabled = true;
    try {{
      const actualBuyField = form.elements.namedItem("actual_buy_price");
      const positionQuantityField = form.elements.namedItem("position_quantity");
      const payload = {{
        actual_buy_price: actualBuyField ? Number(actualBuyField.value) : null,
        position_quantity: positionQuantityField
          ? Number(positionQuantityField.value)
          : null,
        exit_quantity: Number(form.elements.exit_quantity.value),
        exit_price: Number(form.elements.exit_price.value),
        exit_date: form.elements.exit_date.value,
        notes: form.elements.notes.value
      }};
      const response = await fetch(
        `/api/tradebook/${{encodeURIComponent(form.dataset.tradeId)}}/exits`,
        {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify(payload)
        }}
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not save this exit fill.");
      window.location.reload();
    }} catch (error) {{
      status.textContent = error.message || "Could not save this exit fill.";
      status.classList.add("error");
      button.disabled = false;
    }}
  }});
}}
tradeForm.addEventListener("submit", async event => {{
  event.preventDefault();
  formStatus.classList.remove("error");
  const screenshot = document.getElementById("screenshot").files[0];
  if (screenshot && screenshot.size > 8 * 1024 * 1024) {{
    formStatus.textContent = "Choose a screenshot no larger than 8 MB.";
    formStatus.classList.add("error");
    return;
  }}
  formStatus.textContent = "Saving trade setup and screenshot...";
  saveButton.disabled = true;
  try {{
    const payload = {{
      symbol: document.getElementById("symbol").value,
      buy_price: Number(buyPriceInput.value),
      target_price: Number(targetPriceInput.value),
      sector: document.getElementById("sector").value,
      industry: document.getElementById("industry").value,
      stop_loss: Number(stopLossInput.value),
      investment_amount: Number(document.getElementById("investment-amount").value),
      buy_date: document.getElementById("buy-date").value,
      notes: document.getElementById("notes").value,
      screenshot_base64: screenshot ? await imageToBase64(screenshot) : ""
    }};
    const response = await fetch("/api/tradebook", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(payload)
    }});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Could not save this trade.");
    window.location.assign("/tradebook");
  }} catch (error) {{
    formStatus.textContent = error.message || "Could not save this trade.";
    formStatus.classList.add("error");
    saveButton.disabled = false;
  }}
}});
</script>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


@app.post("/api/tradebook")
def create_tradebook_record(trade: TradeRecordCreate) -> dict[str, Any]:
    """Validate and persist one tradebook entry and its screenshot."""
    try:
        return save_trade_record(trade)
    except TradeRecordValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not save the tradebook entry: {exc}"
        ) from exc


@app.post("/api/tradebook/{trade_id}/exits")
def add_tradebook_exit(
    trade_id: str, exit_record: TradeExitCreate
) -> dict[str, Any]:
    """Save one exit fill and return the updated position outcome."""
    try:
        return record_trade_exit(trade_id, exit_record)
    except TradeRecordNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TradeRecordAlreadyClosedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TradeRecordValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not save the exit fill: {exc}"
        ) from exc


@app.post("/api/tradebook/{trade_id}/screenshot")
def attach_tradebook_screenshot(
    trade_id: str, screenshot: TradeScreenshotCreate
) -> dict[str, str]:
    try:
        filename = add_trade_screenshot(trade_id, screenshot.screenshot_base64)
        return {"screenshot": filename}
    except TradeRecordNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TradeScreenshotExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TradeRecordValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not save the screenshot: {exc}"
        ) from exc


@app.get("/tradebook-images/{filename}")
def tradebook_image(filename: str) -> FileResponse:
    """Serve a locally saved trade screenshot without accepting arbitrary paths."""
    if Path(filename).name != filename or Path(filename).suffix not in {
        ".png",
        ".jpg",
        ".webp",
    }:
        raise HTTPException(status_code=404, detail="Screenshot not found.")
    image_path = (TRADEBOOK_IMAGES_PATH / filename).resolve()
    if image_path.parent != TRADEBOOK_IMAGES_PATH.resolve() or not image_path.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found.")
    return FileResponse(image_path)


@app.post("/api/stock-notes")
def update_stock_note(update: StockNoteUpdate) -> dict[str, Any]:
    """Save a stock note or remove it when the submitted note is blank."""
    if not update.symbol.strip():
        raise HTTPException(status_code=422, detail="A stock symbol is required.")
    try:
        removed = save_stock_note(update.symbol, update.note, MASTERDATA_PATH)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not update the master-data workbook: {exc}",
        ) from exc
    return {
        "symbol": update.symbol.strip().upper(),
        "note": update.note.strip(),
        "removed": removed,
    }


@app.post("/api/stock-ignores")
def update_stock_ignore(update: StockIgnoreUpdate) -> dict[str, Any]:
    """Persist whether a stock is marked as ignored."""
    if not update.symbol.strip():
        raise HTTPException(status_code=422, detail="A stock symbol is required.")
    try:
        save_stock_ignore(update.symbol, update.ignored, MASTERDATA_PATH)
        symbol = update.symbol.strip().upper()
        ignored = symbol in load_stock_ignores(MASTERDATA_PATH)
        invested = symbol in load_stock_investments(MASTERDATA_PATH)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not update the master-data workbook: {exc}",
        ) from exc
    return {
        "symbol": symbol,
        "ignored": ignored,
        "invested": invested,
    }


@app.post("/api/stock-investments")
def update_stock_investment(update: StockInvestUpdate) -> dict[str, Any]:
    """Persist whether a stock is marked as an investment."""
    if not update.symbol.strip():
        raise HTTPException(status_code=422, detail="A stock symbol is required.")
    try:
        save_stock_investment(update.symbol, update.invested, MASTERDATA_PATH)
        symbol = update.symbol.strip().upper()
        ignored = symbol in load_stock_ignores(MASTERDATA_PATH)
        invested = symbol in load_stock_investments(MASTERDATA_PATH)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not update the master-data workbook: {exc}",
        ) from exc
    return {
        "symbol": symbol,
        "ignored": ignored,
        "invested": invested,
    }


@app.get("/short-listed-stocks", response_class=HTMLResponse)
def invested_stocks() -> HTMLResponse:
    """Show invested stocks with editable notes and investment controls."""
    invested_symbols = load_stock_investments()
    details_lookup = load_latest_stock_classifications(invested_symbols)
    stock_details_lookup = load_stock_details_lookup()
    notes_lookup = load_stock_notes()

    def stock_sort_key(symbol: str) -> tuple[bool, str, bool, str, str]:
        sector = details_lookup.get(symbol, {}).get("sector") or ""
        industry = stock_details_lookup.get(symbol, {}).get("industry", "").strip()
        return (
            not bool(sector),
            sector.casefold(),
            not bool(industry),
            industry.casefold(),
            symbol,
        )

    ordered_symbols = sorted(
        invested_symbols,
        key=stock_sort_key,
    )
    rows_by_sector: dict[str, list[str]] = {}
    for symbol in ordered_symbols:
        details = details_lookup.get(symbol, {})
        sector = (details.get("sector") or "").strip()
        sector_label = sector or "—"
        sector_rows = rows_by_sector.setdefault(sector_label, [])
        serial_number = len(sector_rows) + 1
        market_cap = details.get("market_cap", "")
        stock_details = stock_details_lookup.get(symbol, {})
        company_name = stock_details.get("name", "")
        industry = stock_details.get("industry", "")
        cap_class = market_cap.casefold().replace(" ", "-")
        escaped_symbol = html.escape(symbol, quote=True)
        escaped_company_name = html.escape(company_name) if company_name else "—"
        escaped_industry = html.escape(industry) if industry else "—"
        escaped_market_cap = html.escape(market_cap) if market_cap else "—"
        saved_note = html.escape(notes_lookup.get(symbol, ""))
        row_html = (
            f"<tr class='investment-row' data-symbol='{escaped_symbol}'>"
            f"<td class='investment-sno'>{serial_number}</td>"
            f"<td class='investment-symbol'>{_render_tradingview_link(symbol)}</td>"
            f"<td class='investment-company-name'>{escaped_company_name}</td>"
            f"<td class='investment-industry'>{escaped_industry}</td>"
            "<td class='investment-market-cap'>"
            f"<span class='market-cap-pill {cap_class}'>"
            f"{escaped_market_cap}</span></td>"
            f"<td><span class='daily-indicator shortlist-indicator' data-symbol='{escaped_symbol}' "
            "data-exchange='NSE'>Loading…</span></td>"
            "<td><span class='speed-score'>Loading…</span></td>"
            "<td class='investment-notes'><form class='investment-note-form' "
            f"data-symbol='{escaped_symbol}'>"
            f"<textarea class='investment-note-input' rows='2' "
            f"aria-label='Note for {escaped_symbol}' "
            "placeholder='Add a note about this investment'>"
            f"{saved_note}</textarea>"
            "<button class='investment-save-button' type='submit'>Save note</button>"
            "<span class='investment-note-status' aria-live='polite'></span>"
            "</form></td>"
            "<td class='investment-action'><label>"
            f"<input class='investment-toggle' type='checkbox' "
            f"data-symbol='{escaped_symbol}' checked> Invested</label>"
            "<span class='investment-status' aria-live='polite'></span>"
            "</td></tr>"
        )
        sector_rows.append(row_html)
    sector_sections = []
    for sector_label, sector_rows in rows_by_sector.items():
        escaped_sector = html.escape(sector_label)
        sector_sections.append(
            "<details class='investment-sector-group' open>"
            f"<summary class='investment-sector-heading'>{escaped_sector}</summary>"
            "<div class='investment-sector-table-wrap'>"
            "<table class='investment-table' data-indicator-sort='shortlist' "
            "data-indicator-endpoint='/api/daily-indicator'><thead><tr>"
            '<th scope="col">S. No</th><th scope="col">Symbol</th>'
            '<th scope="col">Company name</th><th scope="col">Industry</th>'
            '<th scope="col">Market cap</th><th scope="col">Daily indicator</th>'
            '<th scope="col">Speed score</th><th scope="col">Notes</th>'
            '<th scope="col">Invest</th></tr></thead>'
            f"<tbody>{''.join(sector_rows)}</tbody></table></div></details>"
        )
    sector_sections_html = "".join(sector_sections)
    empty_hidden = " hidden" if ordered_symbols else ""
    table_hidden = " hidden" if not ordered_symbols else ""
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Invested Stocks | Stock Scanner</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --accent:#6558e8; --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.invest-shell {{ width:100%; max-width:1920px; margin:auto;
  padding:30px clamp(18px,3vw,44px) 60px; }}
.invest-topbar {{ display:flex; justify-content:space-between; align-items:center;
  gap:16px; }}
.invest-brand {{ display:flex; align-items:center; gap:11px; font-size:13px;
  font-weight:800; letter-spacing:.3px; }}
.brand-mark {{ width:36px; height:36px; display:grid; place-items:center;
  border-radius:11px; background:var(--ink); color:var(--mint); font-weight:900; }}
.invest-back {{ color:#5f58c2; font-size:12px; font-weight:750; text-decoration:none; }}
.invest-hero {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:24px; margin:24px 0 22px; padding:31px 35px; border-radius:20px;
  color:white; background:radial-gradient(ellipse at 87% 14%,#414b82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.invest-eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 8px; font-size:clamp(28px,4vw,40px); line-height:1.15;
  letter-spacing:-1.3px; }}
.invest-hero p {{ max-width:720px; margin:0; color:#c5ccdd; }}
.invest-total {{ min-width:150px; padding:15px 20px; border:1px solid #ffffff24;
  border-radius:13px; background:#ffffff0b; text-align:center; }}
.invest-total strong {{ display:block; color:var(--mint); font-size:29px; line-height:1.1; }}
.invest-total span {{ color:#c5ccdd; font-size:11px; }}
.invest-toolbar {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:14px; margin-bottom:12px; }}
.invest-toolbar h2 {{ margin:0; font-size:18px; }}
.invest-toolbar p {{ margin:3px 0 0; color:var(--muted); font-size:12px; }}
.invest-toolbar-actions {{ display:flex; align-items:center; gap:8px; }}
.invest-toolbar .copy-symbol-button {{ width:auto; height:38px; gap:7px; padding:0 11px;
  border-color:#dfe4ed; color:#5148b5; background:white; font:inherit;
  font-size:12px; font-weight:700; white-space:nowrap; }}
.invest-toolbar .copy-symbol-button:hover {{ border-color:#9289ed; background:#f7f6ff; }}
.investment-table-wrap {{ display:grid; gap:12px; }}
.investment-sector-group {{ overflow:hidden; border:1px solid var(--line);
  border-radius:14px; background:white; box-shadow:0 6px 18px #25334b08; }}
.investment-sector-heading {{ display:flex; align-items:center; gap:12px;
  padding:15px 18px; color:#fff; background:#17243a; font-size:14px;
  font-weight:800; cursor:pointer; list-style:none; }}
.investment-sector-heading::-webkit-details-marker {{ display:none; }}
.investment-sector-heading:hover {{ background:#22324d; }}
.investment-sector-heading::before {{ width:8px; height:8px; border-right:2px solid var(--mint);
  border-bottom:2px solid var(--mint); content:""; transform:rotate(-45deg);
  transition:transform .15s ease; }}
.investment-sector-group[open] > .investment-sector-heading {{
  border-bottom:1px solid #35445e; }}
.investment-sector-group[open] > .investment-sector-heading::before {{
  transform:rotate(45deg); }}
.investment-sector-table-wrap {{ overflow-x:auto; }}
.investment-table {{ width:100%; min-width:1450px; border-collapse:collapse; text-align:left; }}
.investment-table th {{ padding:13px 15px; color:#758198; background:#f8f9fc;
  font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
.investment-table td {{ padding:12px 15px; border-top:1px solid #edf0f5;
  color:#44516a; vertical-align:middle; }}
.investment-sno {{ width:50px; color:#758198; text-align:center; font-weight:700; }}
.investment-symbol {{ width:10%; font:750 15px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.investment-symbol a {{ color:#293750; text-decoration:none; }}
.investment-symbol a:hover {{ color:var(--accent); text-decoration:underline; }}
.investment-company-name {{ width:18%; font-weight:650; }}
.investment-industry {{ width:13%; }}
.investment-market-cap {{ width:9%; }}
.shortlist-indicator {{ display:block; min-width:140px; color:#25364c; font-size:11px; font-weight:800; }}
.shortlist-indicator small {{ display:block; color:#526078; font-size:10px; font-weight:400; }}
.shortlist-indicator.unavailable {{ color:#a24444; }}
.speed-score {{ display:block; min-width:70px; color:#25364c; font-size:15px; font-weight:800; cursor:help; }}
.speed-score small {{ display:block; color:#526078; font-size:10px; font-weight:400; }}
.market-cap-pill {{ display:inline-flex; padding:5px 9px; border:1px solid #dfe4ed;
  border-radius:999px; color:#64718a; background:#f7f8fc; font-size:10px;
  font-weight:750; white-space:nowrap; }}
.market-cap-pill.large-cap {{ border-color:#d6d0ff; color:#5144b8; background:#f4f2ff; }}
.market-cap-pill.mid-cap {{ border-color:#cce3f6; color:#28638b; background:#f0f8ff; }}
.market-cap-pill.small-cap {{ border-color:#cee8d8; color:#32734a; background:#f1faf4; }}
.investment-notes {{ width:25%; min-width:360px; }}
.investment-note-form {{ display:grid; grid-template-columns:minmax(0,1fr) auto;
  align-items:center; gap:6px; }}
.investment-note-input {{ min-height:46px; width:100%; resize:vertical; padding:7px 9px;
  border:1px solid #dce2ed; border-radius:9px; outline:none; color:var(--ink);
  background:#fcfdff; font:inherit; font-size:12px; line-height:1.4; }}
.investment-note-input:focus {{ border-color:#9c94ef; box-shadow:0 0 0 3px #7569ed1c; }}
.investment-save-button {{ padding:7px 10px; border:1px solid #c9c4f4;
  border-radius:8px; color:#5148b5; background:#f7f6ff; font:inherit;
  font-size:10px; font-weight:750; cursor:pointer; }}
.investment-save-button:hover {{ border-color:#9289ed; background:#eeecff; }}
.investment-save-button:disabled {{ cursor:wait; opacity:.65; }}
.investment-note-status {{ grid-column:1/-1; min-height:12px; color:#32734a; font-size:10px; }}
.investment-note-status:empty {{ display:none; }}
.investment-note-status.error,.investment-status.error {{ color:#b33d45; }}
.investment-action {{ width:130px; }}
.investment-action label {{ display:inline-flex; align-items:center; gap:7px;
  color:#32734a; font-size:11px; font-weight:750; cursor:pointer; white-space:nowrap; }}
.investment-toggle {{ width:16px; height:16px; accent-color:#318354; cursor:pointer; }}
.investment-toggle:disabled {{ cursor:wait; }}
.investment-status {{ display:block; min-height:12px; margin-top:3px;
  color:#32734a; font-size:9px; }}
.investment-empty {{ padding:35px 20px; border:1px dashed #d9deea; border-radius:14px;
  color:var(--muted); background:white; text-align:center; }}
.investment-empty strong {{ display:block; margin-bottom:4px; color:#38465e; font-size:16px; }}
.investment-empty[hidden],.investment-table-wrap[hidden] {{ display:none; }}
@media(max-width:650px) {{
  .invest-shell {{ padding:20px 14px 40px; }}
  .invest-hero {{ align-items:flex-start; flex-direction:column; padding:24px 21px; }}
  .invest-total {{ width:100%; text-align:left; }}
  .investment-table th,.investment-table td {{ padding:10px; }}
}}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="invest-shell">
{_render_primary_navigation("shortlist")}
<section class="invest-hero"><div><span class="invest-eyebrow">YOUR SELECTED STOCKS</span>
<h1>Invested stocks</h1>
<p>One place to review your selected stocks across sectors, update notes, or remove an investment.</p>
</div><div class="invest-total"><strong id="invested-count">{len(ordered_symbols):,}</strong>
<span>Short Listed stocks</span></div></section>
<section class="invest-toolbar"><div><h2>Investment list</h2>
<p>Sector and market cap reflect each stock's latest classified scan. Daily indicator data
may be delayed or change during market hours and is not a buy or sell recommendation.</p></div>
<div class="invest-toolbar-actions">
{render_copy_button(",".join(ordered_symbols), label="Copy all symbols", text="Copy symbols")}
</div></section>
<div id="investment-table-wrap" class="investment-table-wrap"{table_hidden}>
{sector_sections_html}</div>
<div id="investment-empty" class="investment-empty"{empty_hidden}>
<strong>No active investments yet</strong>
Mark a stock as Invest in any sector page and it will appear here.</div>
</main>
<script>
for (const form of document.querySelectorAll(".investment-note-form")) {{
  form.addEventListener("submit", async event => {{
    event.preventDefault();
    const button = form.querySelector(".investment-save-button");
    const status = form.querySelector(".investment-note-status");
    const note = form.querySelector(".investment-note-input").value;
    status.textContent = "Saving...";
    status.classList.remove("error");
    button.disabled = true;
    try {{
      const response = await fetch("/api/stock-notes", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ symbol: form.dataset.symbol, note }})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "The note could not be saved.");
      status.textContent = result.removed ? "Note removed." : "Note saved.";
    }} catch (error) {{
      status.textContent = `Save failed: ${{error.message}}`;
      status.classList.add("error");
    }} finally {{
      button.disabled = false;
    }}
  }});
}}

for (const checkbox of document.querySelectorAll(".investment-toggle")) {{
  checkbox.addEventListener("change", async () => {{
    const row = checkbox.closest(".investment-row");
    const status = row.querySelector(".investment-status");
    const requestedValue = checkbox.checked;
    checkbox.disabled = true;
    status.textContent = "Saving...";
    status.classList.remove("error");
    try {{
      const response = await fetch("/api/stock-investments", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{
          symbol: checkbox.dataset.symbol,
          invested: requestedValue
        }})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Investment status could not be saved.");
      checkbox.checked = result.invested;
      if (!result.invested) {{
        const sectorGroup = row.closest(".investment-sector-group");
        row.remove();
        const sectorRows = sectorGroup.querySelectorAll(".investment-row");
        if (sectorRows.length === 0) {{
          sectorGroup.remove();
        }} else {{
          sectorRows.forEach((sectorRow, index) => {{
            sectorRow.querySelector(".investment-sno").textContent = index + 1;
          }});
        }}
        const remaining = document.querySelectorAll(".investment-row").length;
        document.getElementById("invested-count").textContent = remaining;
        if (remaining === 0) {{
          document.getElementById("investment-table-wrap").hidden = true;
          document.getElementById("investment-empty").hidden = false;
        }}
      }} else {{
        status.textContent = "Investment remains active.";
      }}
    }} catch (error) {{
      checkbox.checked = !requestedValue;
      status.textContent = `Save failed: ${{error.message}}`;
      status.classList.add("error");
    }} finally {{
      checkbox.disabled = false;
    }}
  }});
}}
</script>{DAILY_INDICATOR_SCRIPT}{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


@app.get("/application-settings", response_class=HTMLResponse)
def application_settings_page() -> HTMLResponse:
    """Show and update the application-wide setup-planner settings."""
    try:
        settings = load_application_settings()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read application settings: {exc}"
        ) from exc

    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Application Settings | Stock Scanner</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e4e9f1;
  --mint:#c5f36b; --paper:#f4f6fb; --violet:#7168df; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:
  radial-gradient(ellipse at 12% 18%,#e9edff 0,transparent 34%),var(--paper);
  color:var(--ink); font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,
  "Segoe UI",sans-serif; }}
.settings-shell {{ width:100%; max-width:1100px; margin:auto;
  padding:30px clamp(16px,3vw,42px) 60px; }}
.settings-hero {{ position:relative; overflow:hidden; margin:24px 0 20px;
  padding:clamp(25px,5vw,42px); border-radius:21px; color:white;
  background:radial-gradient(ellipse at 84% 8%,#525da0 0,transparent 36%),
  linear-gradient(125deg,#101b2d,#273454);
  box-shadow:0 18px 42px #19264424; }}
.settings-hero::after {{ position:absolute; right:-42px; bottom:-110px;
  width:280px; height:280px; border:1px solid #ffffff20; border-radius:50%;
  box-shadow:0 0 0 25px #ffffff08,0 0 0 50px #ffffff05; content:""; }}
.eyebrow {{ color:#c5f36b; font-size:10px; font-weight:850;
  letter-spacing:1.6px; text-transform:uppercase; }}
h1 {{ margin:7px 0 9px; font-size:clamp(28px,4vw,40px); line-height:1.15;
  letter-spacing:-1.3px; }}
.settings-hero p {{ max-width:700px; margin:0; color:#d0d7e8; font-size:13px; }}
.settings-card {{ position:relative; z-index:1; padding:24px;
  border:1px solid #e6eaf1; border-radius:18px; background:#ffffffec;
  box-shadow:0 10px 28px #2637520d; backdrop-filter:blur(8px); }}
.section-heading {{ display:flex; align-items:flex-start; justify-content:space-between;
  gap:15px; margin-bottom:19px; }}
.section-heading h2 {{ margin:0; font-size:19px; letter-spacing:-.3px; }}
.section-heading p {{ margin:4px 0 0; color:var(--muted); font-size:12px; }}
.settings-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:13px; }}
.setting-field {{ min-width:0; padding:17px; border:1px solid var(--line);
  border-radius:13px; background:linear-gradient(145deg,#fff,#fafbff); }}
.setting-icon {{ display:grid; width:34px; height:34px; margin-bottom:13px;
  place-items:center; border-radius:10px; color:#5149bb; background:#efedff;
  font-size:11px; font-weight:900; }}
.setting-field:nth-child(2) .setting-icon {{ color:#32734a; background:#edf8e4; }}
.setting-field:nth-child(3) .setting-icon {{ color:#a86426; background:#fff3e4; }}
.setting-field label {{ display:block; margin-bottom:5px; color:#34435b;
  font-size:12px; font-weight:850; }}
.setting-field p {{ min-height:36px; margin:0 0 12px; color:var(--muted);
  font-size:10px; }}
.setting-field input, .setting-field select {{ width:100%; min-height:45px; padding:9px 11px;
  border:1px solid #dfe4ed; border-radius:9px; outline:none; color:var(--ink);
  background:#fff; font:inherit; font-size:16px; font-weight:800; }}
.setting-field input:focus, .setting-field select:focus {{ border-color:var(--violet);
  box-shadow:0 0 0 3px #7168df1c; }}
.setting-unit {{ display:block; margin-top:7px; color:#8992a6; font-size:10px; }}
.settings-note {{ display:flex; gap:11px; margin-top:16px; padding:13px 15px;
  border:1px solid #e6e8fa; border-radius:11px; color:#59657b;
  background:#f7f7ff; font-size:11px; }}
.settings-note strong {{ color:#373e6c; }}
.form-actions {{ display:flex; align-items:center; flex-wrap:wrap; gap:12px;
  margin-top:20px; }}
.save-button {{ min-height:43px; padding:0 19px; border:0; border-radius:10px;
  color:#18243a; background:linear-gradient(135deg,#d9f6a0,var(--mint));
  box-shadow:0 5px 12px #a5d44d2e; font:inherit; font-size:12px;
  font-weight:900; cursor:pointer; transition:transform .15s,box-shadow .15s; }}
.save-button:hover {{ transform:translateY(-1px); box-shadow:0 8px 16px #a5d44d42; }}
.save-button:disabled {{ cursor:wait; opacity:.65; transform:none; }}
.form-status {{ color:#32734a; font-size:12px; }}
.form-status.error {{ color:#b33d45; }}
.file-hint {{ margin-left:auto; color:#8992a6; font-size:10px; }}
@media(max-width:760px) {{
  .settings-grid {{ grid-template-columns:1fr; }}
  .setting-field p {{ min-height:0; }}
}}
@media(max-width:540px) {{
  .settings-shell {{ padding-top:18px; }}
  .settings-card {{ padding:17px; }}
  .file-hint {{ width:100%; margin-left:0; }}
}}
</style></head><body><main class="settings-shell">
{_render_primary_navigation("settings")}
<section class="settings-hero">
<div class="eyebrow">YOUR WORKSPACE, YOUR RULES</div>
<h1>Application settings</h1>
<p>Set the shared values used by the Setup Planner. Save once and the planner will use
them the next time it loads market data and calculates a trade plan.</p>
</section>
<section class="settings-card" aria-labelledby="calculation-settings-heading">
<div class="section-heading"><div>
<h2 id="calculation-settings-heading">Trade calculation defaults</h2>
<p>These values are stored in the application's JSON settings file.</p>
</div></div>
<form id="settings-form">
<div class="settings-grid">
<div class="setting-field"><div class="setting-icon" aria-hidden="true">ATR</div>
<label for="atr-period">ATR lookback period</label>
<p>Trading days used to calculate Wilder's Average True Range.</p>
<input id="atr-period" name="atr_period_days" type="number" min="1" max="500"
step="1" value="{settings.atr_period_days}" required>
<span class="setting-unit">daily price bars</span></div>
<div class="setting-field"><div class="setting-icon" aria-hidden="true">×</div>
<label for="atr-multiplier">ATR stop multiplier</label>
<p>Default ATR multiple; the planner also offers fixed 2× and 3× ATR stop choices.</p>
<input id="atr-multiplier" name="atr_multiplier" type="number" min="0.01"
step="any" value="{settings.atr_multiplier:g}" required>
<span class="setting-unit">× ATR</span></div>
<div class="setting-field"><div class="setting-icon" aria-hidden="true">R:R</div>
<label for="risk-reward-ratio">Risk : reward target</label>
<p>Reward target as a multiple of the risk per share (1R).</p>
<input id="risk-reward-ratio" name="risk_reward_ratio" type="number" min="0.01"
step="any" value="{settings.risk_reward_ratio:g}" required>
<span class="setting-unit">R reward for every 1R risk</span></div>
<div class="setting-field"><div class="setting-icon" aria-hidden="true">₹</div>
<label for="investment-price-source">Investment review price source</label>
<p>Yahoo prices may be delayed or inaccurate; their age is not checked. Yahoo says its data is not intended for trading.</p>
<select id="investment-price-source" name="investment_price_source">
<option value="zerodha" {"selected" if settings.investment_price_source == "zerodha" else ""}>Zerodha</option>
<option value="yfinance" {"selected" if settings.investment_price_source == "yfinance" else ""}>Yahoo Finance</option>
</select><span class="setting-unit">Used for new investment reviews</span></div>
</div>
<div class="settings-note"><span aria-hidden="true">ⓘ</span><span><strong>Applied to new calculations.</strong>
Saved setup records remain as they were when saved; the live planner uses these settings
for market-data lookups and new trade plans.</span></div>
<div class="form-actions"><button class="save-button" id="save-settings" type="submit">
Save settings</button><span class="form-status" id="settings-status" aria-live="polite"></span>
<span class="file-hint">File: application_settings.json</span></div>
</form></section></main>
<script>
document.getElementById("settings-form").addEventListener("submit", async event => {{
  event.preventDefault();
  const form = event.currentTarget;
  const button = document.getElementById("save-settings");
  const status = document.getElementById("settings-status");
  const values = new FormData(form);
  status.textContent = "";
  status.classList.remove("error");
  button.disabled = true;
  try {{
    const response = await fetch("/api/application-settings", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{
        atr_period_days: Number(values.get("atr_period_days")),
        atr_multiplier: Number(values.get("atr_multiplier")),
        risk_reward_ratio: Number(values.get("risk_reward_ratio")),
        investment_price_source: values.get("investment_price_source")
      }})
    }});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Settings could not be saved.");
    status.textContent = "Settings saved. They will be used in the Setup Planner.";
  }} catch (error) {{
    status.textContent = error.message || "Settings could not be saved.";
    status.classList.add("error");
  }} finally {{
    button.disabled = false;
  }}
}});
</script></body></html>"""
    )


@app.post("/api/application-settings")
def update_application_settings(settings: ApplicationSettings) -> dict[str, Any]:
    """Validate and persist application-wide calculation settings."""
    try:
        save_application_settings(settings)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not save application settings: {exc}"
        ) from exc
    return settings.model_dump()


@app.get("/stock-setups", response_class=HTMLResponse)
def stock_setups_page() -> HTMLResponse:
    """Show the setup form and saved shortlisted-stock entry plans."""
    try:
        settings = load_application_settings()
        setups = load_stock_setups()
        shortlisted_symbols = sorted(load_stock_investments())
        setup_symbols = {setup["symbol"] for setup in setups}
        sector_lookup = load_latest_stock_classifications(setup_symbols)
        stock_details_lookup = (
            load_stock_details_lookup() if setup_symbols else {}
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read setup planner data: {exc}"
        ) from exc

    def format_setup_money(value: float | None) -> str:
        return f"₹{value:,.2f}" if value is not None else "—"

    setup_rows = []
    for setup in setups:
        classification = sector_lookup.get(setup["symbol"], {})
        stock_details = stock_details_lookup.get(setup["symbol"], {})
        tradebook_url = "/tradebook?from_setup=1&" + urlencode(
            {
                "symbol": setup["symbol"],
                "buy_price": setup["entry_price"],
                "target_price": setup["target_price"] or "",
                "sector": classification.get("sector", ""),
                "industry": stock_details.get("industry", ""),
                "stop_loss": setup["stop_loss"],
                "investment_amount": setup["total_capital_deployed"] or "",
            }
        )
        stop_percent = (
            (setup["stop_loss"] - setup["ltp"])
            / setup["ltp"]
            * 100
        )
        stop_direction = "below" if stop_percent < 0 else "above"
        stop_class = "negative" if stop_percent < 0 else "positive"
        stop_change = (
            f"<small class='plan-change-{stop_class}'>"
            f"({stop_percent:+.2f}% {stop_direction} LTP)</small>"
        )
        if setup["target_move_percent"] is not None:
            target_percent = setup["target_move_percent"]
            target_direction = "above" if target_percent >= 0 else "below"
            target_class = "positive" if target_percent >= 0 else "negative"
            target_change = (
                f"<small class='plan-change-{target_class}'>"
                f"({target_percent:+.2f}% {target_direction} LTP)</small>"
            )
        else:
            target_change = ""
        deployed_percent = (
            f"<small class='plan-change-positive'>"
            f"({setup['capital_deployed_percent']:.2f}% of total capital)</small>"
            if setup["capital_deployed_percent"] is not None
            else ""
        )
        atr_period = (
            f"{setup['atr_period_days']}-day"
            if setup["atr_period_days"] is not None
            else "period unknown"
        )
        position_size = (
            f"{setup['position_size_shares']:,} shares"
            if setup["position_size_shares"] is not None
            else "—"
        )
        atr_detail = (
            f"<small class='setup-atr-period'>{html.escape(atr_period)}</small>"
        )
        saved_metrics = (
            ("Entry Price", format_setup_money(setup["entry_price"]), ""),
            ("LTP", format_setup_money(setup["ltp"]), ""),
            ("ATR", format_setup_money(setup["atr"]), atr_detail),
            ("Risk per Share · 1R", format_setup_money(setup["risk_per_share"]), ""),
            ("Reward per Share", format_setup_money(setup["reward_per_share"]), ""),
            ("Stop-Loss Price", format_setup_money(setup["stop_loss"]), stop_change),
            ("Expected Target", format_setup_money(setup["target_price"]), target_change),
            ("Total Account Capital", format_setup_money(setup["account_capital"]), ""),
            ("Max Account Risk", format_setup_money(setup["max_account_risk"]), ""),
            ("Actual Rupee Risk", format_setup_money(setup["actual_rupee_risk"]), ""),
            ("Expected Profit", format_setup_money(setup["expected_profit"]), ""),
            ("Position Size", position_size, ""),
            (
                "Total Capital Deployed",
                format_setup_money(setup["total_capital_deployed"]),
                deployed_percent,
            ),
        )
        metrics_html = "".join(
            "<div class='saved-metric'>"
            f"<span>{label}</span><strong>{value}</strong>"
            f"{detail}"
            "</div>"
            for label, value, detail in saved_metrics
        )
        setup_rows.append(
            "<article class='saved-setup-card'>"
            "<header class='saved-setup-header'><div class='saved-setup-identity'>"
            f"<div class='saved-setup-symbol'>{_render_tradingview_link(setup['symbol'])}</div>"
            f"<span class='saved-setup-date'>Saved "
            f"{html.escape(setup['updated_at'].replace('T', ' '))}</span>"
            "</div><div class='saved-setup-actions'>"
            "<button class='purchase-button' type='button' "
            f"data-tradebook-url='{html.escape(tradebook_url, quote=True)}'>"
            "Record Purchase</button>"
            "<button class='delete-button' type='button' "
            f"data-symbol='{html.escape(setup['symbol'], quote=True)}'>Delete</button>"
            "<span class='delete-status' aria-live='polite'></span>"
            "</div></header>"
            f"<div class='saved-metrics-grid'>{metrics_html}</div>"
            "</article>"
        )
    setup_rows = "".join(setup_rows)
    shortlist_options = "".join(
        f"<option value='{html.escape(symbol, quote=True)}'></option>"
        for symbol in shortlisted_symbols
    )
    empty_state = (
        "<p class='empty-state'>No setups saved yet. Add your first stock above.</p>"
        if not setups
        else ""
    )
    table_hidden = " hidden" if not setups else ""
    configured_atr_option = (
        ""
        if settings.atr_multiplier in (2, 3)
        else (
            '<button class="stop-option" type="button" '
            'data-stop-option="configuredAtr" disabled>'
            f'<span class="stop-option-label">Configured {settings.atr_multiplier:g} × ATR</span>'
            '<span class="stop-option-values">'
            '<strong id="stop-option-price-configuredAtr">—</strong>'
            '<small class="stop-option-loss" title="Percent below entry" '
            'id="stop-option-loss-configuredAtr">—</small></span></button>'
        )
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Setup Planner | Stock Scanner</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.setup-shell {{ width:100%; max-width:1500px; margin:auto;
  padding:20px clamp(16px,3vw,44px) 36px; }}
.setup-hero {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:24px; margin:24px 0 20px; padding:31px clamp(22px,4vw,36px);
  border-radius:20px; color:white;
  background:radial-gradient(ellipse at 87% 14%,#414b82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 8px; font-size:clamp(28px,4vw,40px); line-height:1.15;
  letter-spacing:-1.3px; }}
.setup-hero p {{ max-width:740px; margin:0; color:#c5ccdd; }}
.hero-stat {{ min-width:145px; padding:15px 20px; border:1px solid #ffffff24;
  border-radius:13px; background:#ffffff0b; text-align:center; }}
.hero-stat strong {{ display:block; color:var(--mint); font-size:28px; line-height:1.1; }}
.hero-stat span {{ color:#c5ccdd; font-size:11px; }}
.setup-card,.saved-card {{ padding:16px; border:1px solid var(--line);
  border-radius:16px; background:white; box-shadow:0 6px 20px #25334b09; background:#d9e1f1;}}
.section-heading {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:12px; margin-bottom:15px; }}
.section-heading h2 {{ margin:0; font-size:18px; }}
.section-heading p {{ margin:3px 0 0; color:var(--muted); font-size:12px; }}
.setup-form {{ display:flex; flex-direction:column; gap:8px; }}
.setup-entry-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:13px;
  padding:10px; border:1px solid #e7ebf1; border-radius:10px; background:#f8f9fc; }}
.field {{ display:flex; flex-direction:column; gap:5px; min-width:0; }}
.field label {{ color:#526078; font-size:11px; font-weight:750; }}
.field input {{ width:100%; min-height:42px; padding:9px 11px;
  border:1px solid #dfe4ed; border-radius:9px; outline:none;
  color:var(--ink); background:#fcfdff; font:inherit; font-size:13px; }}
.field input:focus {{ border-color:#9289ed; box-shadow:0 0 0 3px #7569ed1c; }}
.field small {{ color:#8992a6; font-size:10px; }}
.form-actions {{ display:flex; align-items:center; gap:12px; }}
.save-button {{ min-height:42px; padding:0 18px; border:0; border-radius:9px;
  color:#18243a; background:var(--mint); font:inherit; font-size:12px;
  font-weight:850; cursor:pointer; }}
.save-button:hover {{ background:#b9ea59; }}
.save-button:disabled {{ cursor:wait; opacity:.65; }}
.form-status {{ color:#32734a; font-size:12px; }}
.form-status.error {{ color:#b33d45; }}
.saved-card {{ margin-top:20px; }}
.saved-setups-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(520px,1fr));
  gap:13px; }}
.saved-setup-card {{ min-width:0; overflow:hidden; border:1px solid #e2e7f0;
  border-radius:13px; background:#fff; box-shadow:0 4px 14px #25334b08; }}
.saved-setup-header {{ display:flex; justify-content:space-between; align-items:center;
  gap:12px; padding:12px 14px; border-bottom:1px solid #e9edf4; background:#f8f9fc; }}
.saved-setup-identity {{ min-width:0; }}
.saved-setup-symbol {{ color:#293750; font-size:14px; font-weight:850; }}
.saved-setup-symbol a {{ text-decoration:none; }}
.saved-setup-symbol a:hover {{ color:#5148b5; text-decoration:underline; }}
.saved-setup-date {{ display:block; margin-top:3px; color:#8992a6; font-size:9px; }}
.saved-setup-actions {{ display:flex; align-items:center; gap:8px; flex:none; }}
.purchase-button {{ min-height:32px; padding:0 10px; border:0; border-radius:7px;
  color:#18243a; background:var(--mint); font:inherit; font-size:10px;
  font-weight:850; cursor:pointer; white-space:nowrap; }}
.purchase-button:hover {{ background:#b9ea59; }}
.saved-metrics-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr));
  gap:8px; padding:12px; }}
.saved-metric {{ min-width:0; padding:9px; border:1px solid #edf0f5;
  border-radius:8px; background:#fcfdff; }}
.saved-metric>span {{ display:block; min-height:25px; margin-bottom:4px;
  color:#758198; font-size:9px; font-weight:750; }}
.saved-metric>strong {{ display:block; overflow-wrap:anywhere; color:#293750;
  font-size:12px; line-height:1.35; }}
.saved-metric small {{ display:block; margin-top:3px; color:#8992a6; font-size:9px; }}
.calc-panel,.stop-selection-panel {{ padding:15px; border:1px solid #e1e6ef;
  border-radius:12px; background:#f8f9fc; }}
.calc-heading {{ margin:0 0 11px; color:#526078; font-size:11px;
  font-weight:800; letter-spacing:.5px; text-transform:uppercase; }}
.stop-selection-layout {{ display:grid; grid-template-columns:minmax(0,1.8fr) minmax(220px,1fr);
  align-items:stretch; gap:13px; }}
.stop-options-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:9px; }}
.stop-option {{ display:flex; min-width:0; min-height:88px; flex-direction:column;
  align-items:stretch; justify-content:center; gap:4px; padding:10px;
  border:1px solid #e1e6ef; border-radius:10px; color:var(--ink);
  background:white; text-align:left; cursor:pointer; transition:border-color .15s,
  background .15s,transform .15s; }}
.stop-option:hover:not(:disabled) {{ transform:translateY(-1px); border-color:#a6a0ed; }}
.stop-option.selected {{ border-color:#766de0; background:#f3f2ff;
  box-shadow:0 0 0 2px #766de01a; }}
.stop-option:disabled {{ cursor:not-allowed; opacity:.58; }}
.stop-option:focus-visible {{ outline:3px solid #9289ed; outline-offset:2px; }}
.stop-option-label {{ color:#657188; font-size:10px; font-weight:800; }}
.stop-option strong {{ color:#293750; font-size:16px; line-height:1.25; }}
.stop-option-values,.metric-value-row {{ display:flex; min-width:0; align-items:baseline;
  justify-content:space-between; gap:3px; }}
.stop-option-values strong,.metric-value-row strong {{ flex:none; }}
.stop-option-values {{ white-space:nowrap; }}
.stop-option-loss {{ min-height:0; color:#b33d45; font-size:10px; font-weight:850;
  text-align:right; white-space:nowrap; }}
.stop-loss-row {{ display:flex; min-width:0; flex-direction:column; justify-content:center;
  gap:13px; }}
.stop-loss-row .field {{ display:grid; grid-template-columns:minmax(0,1fr) auto;
  align-items:center; gap:5px 8px; }}
.stop-loss-row .field label {{ grid-column:1/-1; }}
.stop-loss-row .field input {{ grid-column:1; min-width:0; }}
.stop-loss-row .field small {{ grid-column:2; margin:0; color:#b33d45;
  font-weight:800; white-space:nowrap; }}
.stop-loss-row .field small.stop-loss-warning {{ grid-column:1/-1; justify-self:end;
  white-space:normal; }}
.stop-loss-row input {{ width:100%; min-height:42px; padding:9px 11px;
  border:1px solid #dfe4ed; border-radius:9px; outline:none; color:var(--ink);
  background:#fff; font:inherit; font-size:14px; font-weight:800; }}
.stop-loss-row input:focus {{ border-color:#9289ed; box-shadow:0 0 0 3px #7569ed1c; }}
.stop-loss-help {{ padding-bottom:10px; color:#8992a6; font-size:10px; }}
.summary-grid {{ display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:9px; }}
.position-grid {{ display:grid;
  grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(100px,.65fr); gap:8px; }}
.position-grid .plan-metric {{ padding:9px; }}
.position-save-actions {{ display:flex; min-width:0; align-items:stretch;
  justify-content:center; }}
.position-save-actions .save-button {{ width:100%; }}
.position-status {{ display:block; margin-top:4px; overflow-wrap:anywhere; }}
.plan-metric {{ min-width:0; padding:12px; border:1px solid #e7ebf1;
  border-radius:9px; background:white; }}
.plan-metric>span {{ display:block; min-height:28px; margin-bottom:6px;
  color:#758198; font-size:10px; font-weight:750; }}
.plan-metric strong {{ display:block; overflow-wrap:anywhere; color:#293750;
  font-size:15px; line-height:1.35; }}
.plan-metric small {{ display:block; margin-top:4px; color:#8992a6; font-size:9px; }}
.metric-value-row small {{ flex:none; margin:0; text-align:right; white-space:nowrap; }}
.metric-value-row #metric-max-risk-percent,.metric-value-row #metric-profit-percent,
.metric-value-row #metric-target-percent {{ font-size:12px; font-weight:850; }}
#metric-max-risk-percent,#stop-loss-help {{ color:#b33d45; }}
#metric-profit-percent,#metric-target-percent,#metric-capital-percent {{ color:#287545; font-size:10px; font-weight: 850;}}
.stop-loss-warning {{ color:#b33d45 !important; font-weight:850; }}
.saved-metric small.plan-change-negative {{ color:#b33d45; font-weight:800; }}
.saved-metric small.plan-change-positive {{ color:#287545; font-weight:800; }}
.delete-button {{ padding:6px 9px; border:1px solid #f0c9cc; border-radius:7px;
  color:#a8323c; background:#fff7f7; font:inherit; font-size:10px;
  font-weight:800; cursor:pointer; }}
.delete-button:hover {{ border-color:#df9da2; background:#fff0f0; }}
.delete-button:disabled {{ cursor:wait; opacity:.65; }}
.delete-status {{ display:block; margin-top:4px; color:#b33d45; font-size:10px; }}
.delete-status:empty {{ display:none; }}
.setup-atr-period {{ display:block; color:#8992a6; font-size:9px; }}
.copy-symbol-control {{ white-space:nowrap; }}
.empty-state {{ margin:0; padding:24px 14px; border:1px dashed #dfe4ed;
  border-radius:11px; color:var(--muted); text-align:center; font-size:13px; }}
{SYMBOL_COPY_CSS}
@media(max-width:820px) {{
  .setup-entry-grid {{ grid-template-columns:repeat(3,minmax(0,1fr)); }}
  .summary-grid {{ grid-template-columns:repeat(3,minmax(0,1fr)); }}
  .saved-metrics-grid {{ grid-template-columns:repeat(3,minmax(0,1fr)); }}
}}
@media(max-width:620px) {{
  .setup-shell {{ padding:8px 8px 16px; }}
  .setup-hero {{ display:none; }}
  .setup-card {{ padding:9px; background: #d9e1f1;}}
  .section-heading {{ margin-bottom:7px; }}
  .section-heading p {{ font-size:10px; }}
  .setup-card>.section-heading p {{ display:none; }}
  .setup-card>.section-heading h2 {{ font-size:14px; }}
  .setup-form {{ gap:7px; }}
  .setup-entry-grid {{ gap:6px; padding:5px; }}
  .setup-entry-grid .field {{ gap:3px; }}
  .setup-entry-grid .field label {{ font-size:9px; }}
  .setup-entry-grid .field input {{ min-height:34px; padding:5px 6px; font-size:11px; }}
  .setup-entry-grid .field small {{ display:none; }}
  .stop-selection-panel,.calc-panel {{ padding:8px; }}
  .stop-selection-panel>.section-heading {{ margin-bottom:5px; }}
  .calc-heading {{ margin-bottom:6px; font-size:10px; }}
  .stop-selection-layout {{ grid-template-columns:minmax(0,1.35fr) minmax(112px,.9fr); gap:7px; }}
  .stop-options-grid,.summary-grid,.position-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
  .position-grid {{ grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(76px,.75fr); gap:4px; }}
  .position-grid .plan-metric {{ padding:5px; }}
  .stop-options-grid {{ gap:5px; }}
  .stop-option {{ min-height:52px; gap:2px; padding:5px; }}
  .stop-option-label,.stop-option-loss {{ font-size:8px; }}
  .stop-option strong {{ font-size:11px; }}
  .stop-option-loss {{ min-height:10px; }}
  .stop-loss-row {{ gap:6px; }}
  .stop-loss-row input {{ min-height:34px; padding:5px 6px; font-size:11px; }}
  .stop-loss-help {{ display:none; }}
  .summary-grid {{ grid-template-columns:repeat(3,minmax(0,1fr)); gap:5px; }}
  .plan-metric {{ padding:6px; }}
  .plan-metric>span {{ min-height:18px; margin-bottom:3px; font-size:8px; line-height:1.2; }}
  .plan-metric strong {{ font-size:11px; }}
  .plan-metric small {{ margin-top:2px; font-size:8px; }}
  .metric-value-row #metric-max-risk-percent,.metric-value-row #metric-profit-percent,
  .metric-value-row #metric-target-percent {{ font-size:10px; }}
  .save-button {{ min-height:34px; }}
  .saved-setups-grid {{ grid-template-columns:1fr; }}
  .saved-metrics-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
  .saved-setup-header {{ align-items:flex-start; }}
}}
@media(max-height:850px) {{
  .setup-shell {{ padding-top:8px; padding-bottom:18px; }}
  .setup-hero {{ margin:8px 0 10px; padding:12px 18px; border-radius:12px; }}
  .setup-hero h1 {{ margin:3px 0 5px; font-size:24px; }}
  .setup-hero p {{ font-size:11px; }}
  .hero-stat {{ min-width:100px; padding:8px 12px; }}
  .hero-stat strong {{ font-size:20px; }}
  .setup-card {{ padding:11px; background: #d9e1f1;}}
  .section-heading {{ margin-bottom:8px; }}
  .setup-form {{ gap:6px; }}
  .setup-entry-grid {{ padding:7px; }}
  .field input {{ min-height:35px; padding:6px 8px; }}
  .stop-selection-panel,.calc-panel {{ padding:9px; }}
  .calc-heading {{ margin-bottom:6px; }}
  .stop-selection-layout {{ gap:8px; }}
  .stop-options-grid {{ gap:6px; }}
  .stop-option {{ min-height:62px; gap:2px; padding:7px; }}
  .stop-option strong {{ font-size:13px; }}
  .stop-option-loss {{ min-height:12px; font-size:9px; }}
  .stop-loss-row {{ gap:7px; }}
  .stop-loss-row input {{ min-height:35px; padding:6px 8px; }}
  .summary-grid,.position-grid {{ gap:6px; }}
  .plan-metric {{ padding:7px; }}
  .plan-metric>span {{ min-height:20px; margin-bottom:3px; font-size:9px; }}
  .plan-metric strong {{ font-size:12px; }}
  .form-actions {{ min-height:34px; }}
}}
@media(max-height:680px) {{
  .setup-hero {{ display:none; }}
  .setup-shell {{ padding-top:4px; padding-bottom:8px; }}
  .site-header {{ top:3px; flex-direction:row; align-items:center; gap:5px;
    padding:5px 7px; border-radius:11px; }}
  .site-brand {{ gap:0; }}
  .site-brand-mark {{ width:26px; height:26px; border-radius:8px; }}
  .site-brand-copy {{ display:none; }}
  .site-navigation {{ flex:1; flex-wrap:nowrap; justify-content:flex-start;
    min-width:0; gap:2px; overflow-x:auto; padding:2px; scrollbar-width:none; }}
  .site-navigation::-webkit-scrollbar {{ display:none; }}
  .site-nav-link,.site-nav-refresh {{ flex:none; min-height:25px; padding:0 5px;
    font-size:8px; }}
  .setup-card {{ padding:7px; }}
  .setup-card>.section-heading p {{ display:none; }}
  .setup-card>.section-heading h2 {{ font-size:14px; }}
  .setup-form {{ gap:4px; }}
  .setup-entry-grid {{ gap:4px; padding:5px; }}
  .setup-entry-grid .field {{ gap:2px; }}
  .setup-entry-grid .field label {{ font-size:8px; }}
  .setup-entry-grid .field input {{ min-height:29px; padding:4px; font-size:10px; }}
  .setup-entry-grid .field small {{ display:none; }}
  .stop-selection-panel,.calc-panel {{ padding:5px; }}
  .calc-heading {{ margin-bottom:4px; font-size:9px; }}
  .stop-selection-layout {{ gap:5px; }}
  .stop-options-grid {{ gap:3px; }}
  .stop-option {{ min-height:42px; gap:1px; padding:4px; }}
  .stop-option-label,.stop-option-loss {{ font-size:7px; }}
  .stop-option strong {{ font-size:10px; }}
  .stop-option-loss {{ min-height:9px; }}
  .stop-loss-row {{ gap:4px; }}
  .stop-loss-row .field {{ grid-template-columns:minmax(0,1fr) auto; gap:3px 4px; }}
  .stop-loss-row .field label {{ font-size:8px; }}
  .stop-loss-row .field small {{ font-size:7px; }}
  .stop-loss-row .field small.stop-loss-warning {{ justify-self:start; }}
  .stop-loss-row input {{ min-height:29px; padding:4px; font-size:10px; }}
  .summary-grid {{ grid-template-columns:repeat(4,minmax(0,1fr)); gap:3px; }}
  .position-grid {{ gap:4px; }}
  .plan-metric {{ padding:4px; }}
  .position-grid .plan-metric {{ padding:4px; }}
  .plan-metric>span {{ min-height:17px; margin-bottom:2px; font-size:7px; line-height:1.1; }}
  .plan-metric strong {{ font-size:8px; }}
  .plan-metric small {{ margin-top:1px; font-size:6px; }}
  .metric-value-row #metric-max-risk-percent,.metric-value-row #metric-profit-percent
    {{ font-size:8px; }}
  .metric-value-row #metric-target-percent {{ font-size:7.5px; }}
  .metric-value-row {{ gap:1px; }}
  .save-button {{ min-height:28px; padding:0 12px; font-size:10px; }}
  .form-status {{ font-size:9px; }}
}}
</style></head><body><main class="setup-shell">
{_render_primary_navigation("setups")}
<section class="setup-hero"><div><div class="eyebrow">PLAN YOUR NEXT MOVE</div>
<h1>Stock Setup Planner</h1>
<p>Plan a trade from the latest price and {settings.atr_period_days}-day ATR. Choose an existing Shortlist symbol
or enter a new one; saving a symbol again updates its setup.</p>
</div><div class="hero-stat"><strong>{len(setups)}</strong><span>Saved setups</span></div></section>
<section class="setup-card" aria-labelledby="setup-form-heading">
<div class="section-heading"><div><h2 id="setup-form-heading">Add or update a setup</h2>
<p>Choose a stop reference or enter a custom stop. Risk and sizing update from your selected
stop and the configured {settings.risk_reward_ratio:g}:1 target.
<a href="/application-settings">Edit application settings</a>.</p></div></div>
<form class="setup-form" id="setup-form">
<div class="setup-entry-grid">
<div class="field"><label for="setup-symbol">Stock symbol</label>
<input id="setup-symbol" name="symbol" list="shortlist-symbols" maxlength="40"
autocomplete="off" placeholder="e.g. INFY" required>
<datalist id="shortlist-symbols">{shortlist_options}</datalist></div>
<div class="field"><label for="account-capital">Total account capital (₹)</label>
<input id="account-capital" name="account_capital" type="number" min="0.01"
step="any" inputmode="decimal" placeholder="Enter your total capital" required>
<small>Maximum account risk is calculated as 1% of this amount.</small></div>
<div class="field"><label for="entry-price">Entry price · LTP (editable)</label>
<input id="entry-price" name="entry_price" type="number" min="0.01" step="any"
inputmode="decimal" aria-label="Entry price, prefilled from LTP and editable" required>
<small id="market-data-source">LTP loads after selecting a symbol.</small></div>
</div>
<section class="stop-selection-panel" aria-labelledby="stop-selection-heading">
<div class="section-heading"><h3 class="calc-heading" id="stop-selection-heading">
Stop-loss reference</h3></div>
<div class="stop-selection-layout">
<div class="stop-options-grid">
<button class="stop-option" type="button" data-stop-option="ema10" disabled>
<span class="stop-option-label">10EMA</span>
<span class="stop-option-values">
<strong id="stop-option-price-ema10">—</strong>
<small class="stop-option-loss" title="Percent below entry" id="stop-option-loss-ema10">—</small></span></button>
<button class="stop-option" type="button" data-stop-option="ema20" disabled>
<span class="stop-option-label">20EMA</span>
<span class="stop-option-values">
<strong id="stop-option-price-ema20">—</strong>
<small class="stop-option-loss" title="Percent below entry" id="stop-option-loss-ema20">—</small></span></button>
<button class="stop-option" type="button" data-stop-option="atr2" disabled>
<span class="stop-option-label">2 × ATR</span>
<span class="stop-option-values">
<strong id="stop-option-price-atr2">—</strong>
<small class="stop-option-loss" title="Percent below entry" id="stop-option-loss-atr2">—</small></span></button>
<button class="stop-option" type="button" data-stop-option="atr3" disabled>
<span class="stop-option-label">3 × ATR</span>
<span class="stop-option-values">
<strong id="stop-option-price-atr3">—</strong>
<small class="stop-option-loss" title="Percent below entry" id="stop-option-loss-atr3">—</small></span></button>
{configured_atr_option}
</div>
<div class="stop-loss-row"><div class="field">
<label for="stop-loss">Stop-loss price · editable (₹)</label>
<input id="stop-loss" name="stop_loss" type="number" min="0.01" step="any"
inputmode="decimal" placeholder="Select a reference or enter a price" required>
<small id="stop-loss-help">Below entry</small>
</div><div class="stop-loss-help">
<span id="market-average-source">Moving averages and ATR values load after selecting a stock.</span>
</div></div>
</div>
</section>
<section class="calc-panel" aria-label="Trade plan calculations">
<h3 class="calc-heading">Risk and reward calculations</h3>
<div class="summary-grid">
<div class="plan-metric"><span>Expected R:R</span>
<strong id="metric-rr">—</strong></div>
<div class="plan-metric"><span>Max account risk · 1%</span>
<div class="metric-value-row"><strong id="metric-max-risk">—</strong>
<small id="metric-max-risk-percent" title="Percent of account capital">—</small></div></div>
<div class="plan-metric"><span>Actual risk per share</span>
<div class="metric-value-row">
<strong id="metric-risk-per-share">—</strong>
</div>
<small id="metric-actual-risk-total" title="Total position risk">Total risk: —</small></div>
<div class="plan-metric"><span>Expected profit</span>
<div class="metric-value-row"><strong id="metric-profit">—</strong>
<small id="metric-profit-percent" title="Expected profit as a percent of account capital">—</small></div></div>
<div class="plan-metric"><span>Expected target price</span>
<div class="metric-value-row"><strong id="metric-target">—</strong>
<small id="metric-target-percent" title="Difference from live LTP">—</small></div></div>
</div></section>
<section class="calc-panel" aria-label="Position sizing">
<h3 class="calc-heading">Position sizing</h3>
<div class="position-grid">
<div class="plan-metric"><span>Position size</span>
<strong id="metric-position-size">—</strong></div>
<div class="plan-metric"><span>Total capital deployed</span>
<div class="metric-value-row"><strong id="metric-capital-deployed">—</strong>
<small id="metric-capital-percent" title="Deployed capital as a percent of account capital">—</small></div></div>
<div class="position-save-actions"><button class="save-button" id="save-button" type="submit">
Save setup</button></div>
</div></section>
<span class="form-status position-status" id="form-status" aria-live="polite"></span>
</form></section>
<section class="saved-card" aria-labelledby="saved-setups-heading">
<div class="section-heading"><div><h2 id="saved-setups-heading">Saved setups</h2>
<p>The full plan, including account risk, share size, deployed capital, and target metrics,
is saved in the <strong>{STOCK_SETUPS_SHEET_NAME}</strong> worksheet.</p>
</div></div>
{empty_state}<div class="saved-setups-grid"{table_hidden}>{setup_rows}</div></section>
</main><script>
const symbolInput = document.getElementById("setup-symbol");
const capitalInput = document.getElementById("account-capital");
const entryPriceInput = document.getElementById("entry-price");
const stopLossInput = document.getElementById("stop-loss");
const marketDataSource = document.getElementById("market-data-source");
const marketAverageSource = document.getElementById("market-average-source");
const lookupStatus = document.getElementById("form-status");
let latestPrice = null;
let latestAtr = null;
let latestEma10 = null;
let latestEma20 = null;
let selectedStopOption = null;
let lastLoadedSymbol = "";
let entryPriceWasEdited = false;
let lookupSequence = 0;
let lookupTimer = null;
const planSettings = {json.dumps(settings.model_dump())};
const defaultStopOption = planSettings.atr_multiplier === 2 ? "atr2"
  : planSettings.atr_multiplier === 3 ? "atr3" : "configuredAtr";
selectedStopOption = defaultStopOption;

const formatRupees = value => `₹${{value.toLocaleString("en-IN", {{
  minimumFractionDigits: 2, maximumFractionDigits: 2
}})}}`;
const displayMetric = (id, value) => {{
  document.getElementById(id).textContent = value;
}};

function getStopCandidates(entryPrice) {{
  return {{
    ema10: latestEma10,
    ema20: latestEma20,
    atr2: Number.isFinite(latestAtr) ? entryPrice - (2 * latestAtr) : null,
    atr3: Number.isFinite(latestAtr) ? entryPrice - (3 * latestAtr) : null,
    configuredAtr: Number.isFinite(latestAtr)
      ? entryPrice - (planSettings.atr_multiplier * latestAtr) : null
  }};
}}

function updateStopOptions() {{
  const entryPrice = Number(entryPriceInput.value);
  const hasEntry = Number.isFinite(entryPrice) && entryPrice > 0;
  const candidates = getStopCandidates(entryPrice);
  let selectedPrice = null;
  for (const button of document.querySelectorAll(".stop-option")) {{
    const key = button.dataset.stopOption;
    const price = candidates[key];
    const hasPrice = Number.isFinite(price) && price > 0;
    const valid = hasEntry && hasPrice && price < entryPrice;
    button.disabled = !valid;
    button.classList.toggle("selected", selectedStopOption === key && valid);
    displayMetric(
      `stop-option-price-${{key}}`,
      hasPrice ? formatRupees(price) : "—"
    );
    displayMetric(
      `stop-option-loss-${{key}}`,
      valid
        ? `-${{(((entryPrice - price) / entryPrice) * 100).toFixed(2)}}%`
        : hasEntry && hasPrice && price >= entryPrice ? "Above entry" : "—"
    );
    if (selectedStopOption === key && valid) selectedPrice = price;
  }}
  if (selectedStopOption && hasEntry
      && Number.isFinite(candidates[selectedStopOption])) {{
    if (Number.isFinite(selectedPrice)) {{
      stopLossInput.value = selectedPrice.toFixed(2);
    }} else {{
      selectedStopOption = null;
      stopLossInput.value = "";
    }}
  }}
}}

function updateCalculations() {{
  const capital = Number(capitalInput.value);
  const entryPrice = Number(entryPriceInput.value);
  const hasCapital = Number.isFinite(capital) && capital > 0;
  updateStopOptions();
  const stopLoss = Number(stopLossInput.value);
  const hasMarketData = Number.isFinite(latestPrice) && latestPrice > 0
    && Number.isFinite(latestAtr) && latestAtr > 0
    && Number.isFinite(entryPrice) && entryPrice > 0;
  const maxRisk = hasCapital ? capital * 0.01 : null;
  displayMetric("metric-max-risk", maxRisk === null ? "—" : formatRupees(maxRisk));
  displayMetric(
    "metric-max-risk-percent",
    maxRisk === null ? "—" : `${{((maxRisk / capital) * 100).toFixed(2)}}%`
  );
  displayMetric(
    "metric-rr",
    `${{planSettings.risk_reward_ratio.toLocaleString("en-IN", {{
      maximumFractionDigits: 2
    }})}}:1`
  );
  const validStop = Number.isFinite(stopLoss) && stopLoss > 0
    && Number.isFinite(entryPrice) && stopLoss < entryPrice;
  if (!hasMarketData || !validStop) {{
    for (const id of ["metric-risk-per-share", "metric-target", "metric-profit",
      "metric-position-size", "metric-capital-deployed"]) displayMetric(id, "—");
    displayMetric("metric-target-percent", "—");
    displayMetric("metric-profit-percent", "—");
    displayMetric("metric-actual-risk-total", "Total risk: —");
    displayMetric("metric-capital-percent", "—");
    if (hasMarketData && Number.isFinite(stopLoss) && stopLoss >= entryPrice) {{
      document.getElementById("stop-loss-help").textContent =
        "Must be below entry.";
      document.getElementById("stop-loss-help").classList.add("stop-loss-warning");
    }} else {{
      document.getElementById("stop-loss-help").textContent =
        "Below entry";
      document.getElementById("stop-loss-help").classList.remove("stop-loss-warning");
    }}
    return;
  }}

  const riskPerShare = entryPrice - stopLoss;
  const rewardPerShare = planSettings.risk_reward_ratio * riskPerShare;
  const target = entryPrice + rewardPerShare;
  const targetPercentFromLtp = ((target - latestPrice) / latestPrice) * 100;
  const shares = hasCapital ? Math.floor(maxRisk / riskPerShare) : 0;
  const deployed = shares * entryPrice;
  const actualRisk = shares * riskPerShare;
  const expectedProfit = shares * rewardPerShare;
  const profitPercent = hasCapital ? (expectedProfit / capital) * 100 : null;
  displayMetric("metric-risk-per-share", formatRupees(riskPerShare));
  displayMetric(
    "metric-actual-risk-total",
    hasCapital
      ? `Total risk: ${{formatRupees(actualRisk)}}`
      : "Total risk: —"
  );
  displayMetric("metric-target", formatRupees(target));
  displayMetric(
    "metric-target-percent",
    Math.abs(targetPercentFromLtp) < 0.005
      ? "0.00%"
      : `${{targetPercentFromLtp > 0 ? "+" : "-"}}${{Math.abs(targetPercentFromLtp).toFixed(2)}}%`
  );
  const stopLossHelp = document.getElementById("stop-loss-help");
  stopLossHelp.textContent = "";
  stopLossHelp.classList.remove("stop-loss-warning");
  displayMetric("metric-position-size", hasCapital ? `${{shares.toLocaleString("en-IN")}} shares` : "—");
  displayMetric("metric-capital-deployed", hasCapital ? formatRupees(deployed) : "—");
  displayMetric("metric-capital-percent", hasCapital
    ? `${{((deployed / capital) * 100).toFixed(2)}}%` : "—");
  displayMetric("metric-profit", hasCapital ? formatRupees(expectedProfit) : "—");
  displayMetric(
    "metric-profit-percent",
    profitPercent === null ? "—" : `${{profitPercent.toFixed(2)}}%`
  );
}}

async function loadMarketData() {{
  const symbol = symbolInput.value.trim().toUpperCase();
  if (!symbol) return;
  if (symbol !== lastLoadedSymbol) {{
    latestPrice = null;
    latestAtr = null;
    latestEma10 = null;
    latestEma20 = null;
    selectedStopOption = defaultStopOption;
    stopLossInput.value = "";
    entryPriceWasEdited = false;
    entryPriceInput.value = "";
    updateCalculations();
  }}
  const sequence = ++lookupSequence;
  lookupStatus.textContent =
    `Loading ${{planSettings.atr_period_days}}-day ATR, moving averages, and latest price...`;
  lookupStatus.classList.remove("error");
  try {{
    const response = await fetch(
      `/api/stock-setups/market-data?symbol=${{encodeURIComponent(symbol)}}`
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Market data could not be loaded.");
    if (sequence !== lookupSequence || symbol !== symbolInput.value.trim().toUpperCase()) return;
    latestPrice = Number(result.ltp);
    if (!Number.isFinite(latestPrice) || latestPrice <= 0) {{
      throw new Error("The latest price returned for this symbol is invalid.");
    }}
    latestAtr = Number(result.atr);
    if (!Number.isFinite(latestAtr) || latestAtr <= 0) {{
      throw new Error(
        `The ${{planSettings.atr_period_days}}-day ATR returned for this symbol is invalid.`
      );
    }}
    latestEma10 = Number(result.ema_10);
    latestEma20 = Number(result.ema_20);
    if (![latestEma10, latestEma20].every(
      value => Number.isFinite(value) && value > 0
    )) {{
      throw new Error("The moving-average prices returned for this symbol are invalid.");
    }}
    if (!entryPriceWasEdited) entryPriceInput.value = latestPrice.toFixed(2);
    lastLoadedSymbol = symbol;
    updateCalculations();
    marketAverageSource.textContent =
      `10EMA, 20EMA and ATR values · daily prices as of ${{result.price_as_of}}`;
    marketDataSource.textContent =
      `LTP ${{formatRupees(latestPrice)}} · ${{result.price_source}} · as of ${{result.price_as_of}}. Price may be delayed.`;
    lookupStatus.textContent = "Market data loaded. Review the calculated trade plan.";
  }} catch (error) {{
    if (sequence !== lookupSequence) return;
    latestPrice = null;
    latestAtr = null;
    latestEma10 = null;
    latestEma20 = null;
    selectedStopOption = defaultStopOption;
    stopLossInput.value = "";
    updateCalculations();
    lookupStatus.textContent = error.message || "Market data could not be loaded.";
    lookupStatus.classList.add("error");
    marketDataSource.textContent = "Check the symbol or try again later.";
    marketAverageSource.textContent = "Moving averages and ATR values could not be loaded.";
  }}
}}

symbolInput.addEventListener("input", () => {{
  window.clearTimeout(lookupTimer);
  if (symbolInput.value.trim().toUpperCase() !== lastLoadedSymbol) {{
    latestPrice = null;
    latestAtr = null;
    latestEma10 = null;
    latestEma20 = null;
    selectedStopOption = defaultStopOption;
    stopLossInput.value = "";
    entryPriceWasEdited = false;
    entryPriceInput.value = "";
    updateCalculations();
  }}
  lookupTimer = window.setTimeout(loadMarketData, 600);
}});
symbolInput.addEventListener("change", () => {{
  window.clearTimeout(lookupTimer);
  loadMarketData();
}});
capitalInput.addEventListener("input", updateCalculations);
entryPriceInput.addEventListener("input", () => {{
  entryPriceWasEdited = true;
  updateCalculations();
}});
stopLossInput.addEventListener("input", () => {{
  selectedStopOption = null;
  updateCalculations();
}});
for (const button of document.querySelectorAll(".stop-option")) {{
  button.addEventListener("click", () => {{
    selectedStopOption = button.dataset.stopOption;
    updateCalculations();
  }});
}}

document.getElementById("setup-form").addEventListener("submit", async (event) => {{
  event.preventDefault();
  const form = event.currentTarget;
  const saveButton = document.getElementById("save-button");
  const status = document.getElementById("form-status");
  const formData = new FormData(form);
  status.textContent = "";
  status.classList.remove("error");
  const capital = Number(capitalInput.value);
  const entryPrice = Number(entryPriceInput.value);
  const stopLoss = Number(stopLossInput.value);
  if (!latestPrice || !latestAtr || !Number.isFinite(entryPrice) || entryPrice <= 0
      || !Number.isFinite(capital) || capital <= 0) {{
    status.textContent =
      "Load market data, enter a valid entry price, and provide total account capital.";
    status.classList.add("error");
    return;
  }}
  if (!Number.isFinite(stopLoss) || stopLoss <= 0 || stopLoss >= entryPrice) {{
    status.textContent =
      "Enter a positive stop-loss price below the entry price.";
    status.classList.add("error");
    return;
  }}
  const riskPerShare = entryPrice - stopLoss;
  const shares = Math.floor((capital * 0.01) / riskPerShare);
  if (!Number.isFinite(shares) || shares < 1) {{
    status.textContent = "The 1% risk budget is too small to buy one share at this stop distance.";
    status.classList.add("error");
    return;
  }}
  saveButton.disabled = true;
  try {{
    const response = await fetch("/api/stock-setups", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{
        symbol: formData.get("symbol"),
        entry_price: entryPrice,
        atr: latestAtr,
        account_capital: capital,
        ltp: latestPrice,
        stop_loss: stopLoss
      }})
    }});
    const result = await response.json();
    if (!response.ok) {{
      throw new Error(result.detail || "Could not save this setup.");
    }}
    status.textContent = result.updated
      ? "Setup and full trade plan updated."
      : "Setup and full trade plan saved.";
    window.setTimeout(() => window.location.reload(), 650);
  }} catch (error) {{
    status.textContent = error.message || "Could not save this setup.";
    status.classList.add("error");
    saveButton.disabled = false;
  }}
}});

for (const button of document.querySelectorAll(".delete-button")) {{
  button.addEventListener("click", async () => {{
    const symbol = button.dataset.symbol;
    if (!window.confirm(`Delete the saved setup for ${{symbol}}?`)) return;
    const status = button.nextElementSibling;
    button.disabled = true;
    status.textContent = "Deleting...";
    try {{
      const response = await fetch(
        `/api/stock-setups?symbol=${{encodeURIComponent(symbol)}}`,
        {{ method: "DELETE" }}
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not delete this setup.");
      window.location.reload();
    }} catch (error) {{
      status.textContent = error.message || "Could not delete this setup.";
      button.disabled = false;
    }}
  }});
}}

for (const button of document.querySelectorAll(".purchase-button")) {{
  button.addEventListener("click", () => {{
    const now = new Date();
    const buyDate = [
      now.getFullYear(),
      String(now.getMonth() + 1).padStart(2, "0"),
      String(now.getDate()).padStart(2, "0")
    ].join("-");
    const destination = new URL(
      button.dataset.tradebookUrl, window.location.origin
    );
    destination.searchParams.set("buy_date", buyDate);
    button.disabled = true;
    window.location.assign(destination.href);
  }});
}}
</script>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


@app.post("/api/stock-setups")
def create_stock_setup(setup: StockSetupCreate) -> dict[str, Any]:
    """Validate and save an entry setup."""
    if not setup.symbol.strip():
        raise HTTPException(status_code=422, detail="A stock symbol is required.")
    values_to_validate = [
        (setup.entry_price, "Entry price"),
        (setup.atr, "ATR"),
        (setup.account_capital, "Total account capital"),
        (setup.ltp, "Latest market price"),
    ]
    if setup.stop_loss is not None:
        values_to_validate.append((setup.stop_loss, "Stop-loss price"))
    for value, label in values_to_validate:
        if not math.isfinite(value):
            raise HTTPException(
                status_code=422, detail=f"{label} must be a finite number."
            )
    try:
        settings = load_application_settings()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read application settings: {exc}"
        ) from exc
    stop_loss = setup.stop_loss
    if stop_loss is None:
        risk_per_share = settings.atr_multiplier * setup.atr
        stop_loss = setup.entry_price - risk_per_share
    else:
        risk_per_share = setup.entry_price - stop_loss
    if not math.isfinite(risk_per_share) or risk_per_share <= 0:
        raise HTTPException(
            status_code=422,
            detail="The stop-loss price must be below the entry price.",
        )
    if not math.isfinite(stop_loss) or stop_loss <= 0:
        raise HTTPException(
            status_code=422,
            detail="The stop-loss price must be a positive finite number.",
        )
    max_account_risk = setup.account_capital * 0.01
    fractional_position_size = max_account_risk / risk_per_share
    if not math.isfinite(fractional_position_size):
        raise HTTPException(
            status_code=422, detail="The calculated position size is not finite."
        )
    if math.floor(fractional_position_size) < 1:
        raise HTTPException(
            status_code=422,
            detail=(
                "The 1% account-risk budget is too small to buy one share at the "
                "selected stop-loss distance."
            ),
        )
    try:
        return save_stock_setup(setup, settings=settings)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not save the stock setup: {exc}"
        ) from exc


@app.delete("/api/stock-setups")
def remove_stock_setup(symbol: str) -> dict[str, Any]:
    """Delete one saved setup by symbol."""
    if not symbol.strip():
        raise HTTPException(status_code=422, detail="A stock symbol is required.")
    if len(symbol.strip()) > 40:
        raise HTTPException(
            status_code=422, detail="Stock symbols must be 40 characters or fewer."
        )
    try:
        removed = delete_stock_setup(symbol)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not delete the stock setup: {exc}"
        ) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="Stock setup not found.")
    return {"symbol": symbol.strip().upper(), "deleted": True}


@app.get("/api/stock-setups/market-data")
def stock_setup_market_data(symbol: str) -> dict[str, Any]:
    """Return configured ATR, EMA values, and the latest NSE price."""
    try:
        settings = load_application_settings()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read application settings: {exc}"
        ) from exc
    try:
        return fetch_stock_setup_market_data(symbol, settings=settings)
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/weekly-sector-rankings", response_class=HTMLResponse)
def weekly_sector_rankings() -> HTMLResponse:
    """Show every sector ranked for each populated week in the latest months."""
    months = build_sector_summary()["months"]
    month_links = (
        "<a href='#all-weekly-rankings'>Complete rankings</a>"
        + "".join(
            f"<a href='#weekly-month-{month['key']}'>{month['label']}</a>"
            for month in reversed(months)
        )
    )
    month_charts = "".join(
        _render_weekly_month_chart(month) for month in reversed(months)
    )
    month_rankings = "".join(
        _render_weekly_month_rankings(month) for month in reversed(months)
    )
    week_count = sum(len(month["weekly_rankings"]) for month in months)
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>Weekly Sector Rankings | Stock Scanner</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --accent:#6558e8; --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
html {{ scroll-behavior:smooth; }}
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.weekly-shell {{ width:100%; max-width:1920px; margin:auto;
  padding:30px clamp(16px,2vw,34px) 60px; }}
.weekly-topbar {{ display:flex; justify-content:space-between; align-items:center;
  gap:16px; }}
.weekly-brand {{ display:flex; align-items:center; gap:11px; font-size:13px;
  font-weight:800; letter-spacing:.3px; }}
.brand-mark {{ width:36px; height:36px; display:grid; place-items:center;
  border-radius:11px; background:var(--ink); color:var(--mint); font-weight:900; }}
.weekly-back {{ color:#5f58c2; font-size:12px; font-weight:750; text-decoration:none; }}
.weekly-hero {{ margin:24px 0 20px; padding:30px 34px; border-radius:19px;
  color:white; background:radial-gradient(ellipse at 87% 14%,#414b82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.weekly-eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 8px; font-size:clamp(27px,4vw,38px); line-height:1.15;
  letter-spacing:-1.3px; }}
.weekly-hero p {{ margin:0; color:#c5ccdd; }}
.weekly-summary {{ display:flex; flex-wrap:wrap; gap:9px; margin-top:17px; }}
.weekly-summary span {{ padding:6px 10px; border:1px solid #ffffff24;
  border-radius:999px; color:#e0e5f1; background:#ffffff0b; font-size:11px; }}
.month-nav {{ display:flex; flex-wrap:wrap; align-items:center; gap:9px; margin:0 0 25px; }}
.month-nav-label {{ color:var(--muted); font-size:11px; font-weight:800; letter-spacing:.8px; }}
.month-nav a {{ padding:7px 11px; border:1px solid var(--line); border-radius:999px;
  background:white; color:#49566d; font-size:12px; font-weight:650; text-decoration:none; }}
.weekly-month {{ margin-top:24px; scroll-margin-top:16px; }}
.weekly-month-heading {{ display:flex; align-items:baseline; justify-content:space-between;
  gap:12px; margin-bottom:11px; }}
.weekly-month-heading h2 {{ margin:0; font-size:25px; letter-spacing:-.5px; }}
.weekly-month-heading span {{ color:var(--muted); font-size:13px; }}
.all-weekly-rankings {{ margin-top:34px; scroll-margin-top:16px; }}
.weekly-all-sectors-heading h2 {{ margin:0; color:#293750; font-size:23px; }}
.weekly-all-sectors-heading p {{ margin:3px 0 0; color:var(--muted); font-size:12px; }}
.weekly-rankings-month-heading {{ display:flex; justify-content:space-between;
  align-items:baseline; gap:12px; margin:24px 0 10px; }}
.weekly-rankings-month-heading h3 {{ margin:0; color:#38465e; font-size:18px; }}
.weekly-rankings-month-heading span {{ color:var(--muted); font-size:12px; }}
.weekly-card {{ margin:0 0 14px; overflow:hidden; border:1px solid var(--line);
  border-radius:15px; background:white; box-shadow:0 5px 16px #25334b08; }}
.weekly-card-heading {{ display:flex; justify-content:space-between; align-items:center;
  gap:15px; padding:17px 20px; border-bottom:1px solid #edf0f5; }}
.weekly-card-heading h3 {{ margin:2px 0 0; color:#293750; font-size:18px; }}
.eyebrow {{ color:#939db5; font-size:9px; font-weight:800; letter-spacing:1.3px; }}
.weekly-date {{ text-align:right; }}
.weekly-date strong,.weekly-date span {{ display:block; }}
.weekly-date strong {{ color:#45536b; font-size:12px; }}
.weekly-date span {{ color:var(--muted); font-size:10px; }}
.weekly-table-wrap {{ width:100%; overflow-x:auto; }}
.weekly-table {{ width:100%; min-width:760px; border-collapse:collapse; text-align:left; }}
.weekly-table th {{ padding:10px 16px; color:#758198; background:#f8f9fc;
  font-size:9px; font-weight:800; letter-spacing:.9px; text-transform:uppercase; }}
.weekly-table td {{ padding:12px 16px; border-top:1px solid #e8ebf3; }}
.weekly-rank-row:first-child {{ background:#f7f6ff; }}
.weekly-rank {{ width:72px; color:#8d96aa; font:750 11px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.weekly-sector {{ min-width:310px; }}
.weekly-sector-name {{ margin-bottom:7px; }}
.weekly-sector a {{ color:#293750; font-size:13px; font-weight:700; text-decoration:none; }}
.weekly-sector a:hover {{ color:var(--accent); text-decoration:underline; }}
.weekly-rank-row:first-child .weekly-rank,.weekly-rank-row:first-child .weekly-sector a {{
  color:#5549cb; }}
.market-cap-counts {{ display:flex; flex-wrap:wrap; gap:6px; }}
.market-cap-badge {{ display:inline-flex; align-items:center; gap:6px;
  padding:4px 8px; border:1px solid; border-radius:999px; font-size:9px;
  line-height:1.2; white-space:nowrap; }}
.market-cap-badge strong {{ font-size:10px; }}
.market-cap-badge.large-cap {{ border-color:#d6d0ff; color:#5144b8; background:#f4f2ff; }}
.market-cap-badge.mid-cap {{ border-color:#cce3f6; color:#28638b; background:#f0f8ff; }}
.market-cap-badge.small-cap {{ border-color:#cee8d8; color:#32734a; background:#f1faf4; }}
.weekly-count {{ width:110px; color:#38465e; font-size:13px; font-weight:750; }}
.weekly-bar {{ width:100%; min-width:90px; height:7px; overflow:hidden;
  border-radius:99px; background:#edf0f7; }}
.weekly-bar span {{ display:block; height:100%; min-width:3px; border-radius:99px;
  background:linear-gradient(90deg,#7468f0,#a79eff); }}
.weekly-rank-row:first-child .weekly-bar span {{
  background:linear-gradient(90deg,#6255df,#9a8fff); }}
.weekly-share {{ width:80px; color:#7f899e; text-align:right; font-size:11px; }}
.top-five-chart {{ margin:0 0 23px; padding:20px; border:1px solid var(--line);
  border-radius:15px; background:white; box-shadow:0 5px 16px #25334b08; }}
.top-five-chart-heading {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:16px; margin-bottom:13px; }}
.top-five-chart-heading h3 {{ margin:0; color:#293750; font-size:18px; }}
.weekly-all-sectors-heading h3 {{ margin:0; color:#293750; font-size:16px; }}
.top-five-chart-heading p {{ margin:4px 0 0; color:var(--muted); font-size:13px; }}
.top-five-scale {{ flex:none; color:var(--muted); font-size:12px; }}
.top-five-weeks {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr));
  gap:14px; }}
.top-five-week {{ min-width:0; padding:17px; border:1px solid #e9edf4;
  border-radius:11px; background:#fbfcff; }}
.top-five-week-heading {{ display:flex; justify-content:space-between; align-items:baseline;
  gap:8px; padding-bottom:10px; border-bottom:1px solid #e9edf4; }}
.top-five-week-heading h4 {{ margin:0; color:#38465e; font-size:15px; }}
.top-five-week-heading span {{ color:var(--muted); font-size:12px; }}
.top-five-list {{ display:grid; gap:14px; margin:13px 0 0; padding:0; list-style:none; }}
.top-five-entry {{ display:grid; grid-template-columns:28px minmax(0,1fr) 45px;
  align-items:center; gap:10px; }}
.top-five-rank {{ display:grid; width:27px; height:27px; place-items:center;
  border-radius:7px; color:#6558c9; background:#eeecff;
  font:750 11px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.top-five-entry:first-child .top-five-rank {{ color:#32734a; background:#e7f5eb; }}
.top-five-sector {{ min-width:0; }}
.top-five-sector-heading {{ display:flex; align-items:center; justify-content:space-between;
  gap:7px; margin-bottom:5px; }}
.top-five-sector-heading a {{ overflow:hidden; color:#38465e; font-size:13px;
  font-weight:700; text-decoration:none; text-overflow:ellipsis; white-space:nowrap; }}
.top-five-sector-heading a:hover {{ color:var(--accent); text-decoration:underline; }}
.rank-movement {{ flex:none; color:#778198; font-size:10px; font-weight:800; }}
.rank-movement.up {{ color:#25824a; }}
.rank-movement.down {{ color:#bd6b32; }}
.rank-movement.new {{ color:#6558c9; }}
.rank-movement.start {{ color:#8a93a6; }}
.top-five-bar {{ height:6px; overflow:hidden; border-radius:99px; background:#e9edf5; }}
.top-five-bar span {{ display:block; height:100%; min-width:3px; border-radius:99px;
  background:linear-gradient(90deg,#7468f0,#a79eff); }}
.top-five-market-caps {{ display:flex; flex-wrap:wrap; gap:5px; margin-top:6px; }}
.top-five-market-caps .market-cap-badge {{ gap:5px; padding:4px 7px; font-size:9px; }}
.top-five-market-caps .market-cap-badge strong {{ font-size:10px; }}
.top-five-entry:first-child .top-five-bar span {{
  background:linear-gradient(90deg,#3c9660,#8bcf9f); }}
.top-five-count {{ color:#38465e; font-size:12px; font-weight:800; text-align:right; }}
.weekly-all-sectors-heading {{ display:flex; justify-content:space-between;
  align-items:baseline; gap:12px; margin:0 0 10px; }}
.weekly-all-sectors-heading span {{ color:var(--muted); font-size:11px; }}
.weekly-empty {{ padding:18px; border:1px dashed #d9deea; border-radius:12px;
  color:var(--muted); background:white; }}
.weekly-footer {{ margin-top:22px; color:#818ba0; font-size:11px; }}
@media(max-width:600px) {{
  .weekly-shell {{ padding:19px 13px 38px; }}
  .weekly-hero {{ padding:24px 20px; }}
  .weekly-card-heading {{ align-items:flex-start; padding:14px; }}
  .weekly-month-heading h2 {{ font-size:19px; }}
  .top-five-chart {{ padding:14px; }}
  .top-five-chart-heading {{ align-items:flex-start; flex-direction:column; gap:4px; }}
  .top-five-weeks {{ grid-template-columns:1fr; }}
  .weekly-all-sectors-heading {{ align-items:flex-start; flex-direction:column; gap:2px; }}
  .weekly-rankings-month-heading {{ align-items:flex-start; flex-direction:column; gap:2px; }}
  .weekly-table th {{ padding:10px 12px; }}
  .weekly-table td {{ padding:11px 12px; }}
}}
</style></head>
<body><main class="weekly-shell">
{_render_primary_navigation("weekly")}
<section class="weekly-hero"><span class="weekly-eyebrow">WEEK-BY-WEEK SECTOR ACTIVITY</span>
<h1>Weekly Sector Rankings</h1>
<p>See which sectors led each week, and how the rankings shifted over time.</p>
<div class="weekly-summary"><span>Latest {len(months)} months</span>
<span>{week_count} populated weeks</span><span>Ranked by distinct stocks</span></div>
</section>
<nav class="month-nav" aria-label="Jump to a month">
<span class="month-nav-label">JUMP TO</span>{month_links}</nav>
{month_charts}
<section class='all-weekly-rankings' id='all-weekly-rankings'>
<header class='weekly-all-sectors-heading'><div><h2>Complete weekly rankings</h2>
<p>All sectors for every week, grouped by month.</p></div>
<span>Newest weeks first</span></header>
{month_rankings}</section>
<footer class="weekly-footer">Each week includes only stocks observed during that week;
stocks are not carried forward. Sector share is based on the sum of ranked sector counts
for that week. Click a sector to open its month-specific stock list.</footer>
</main></body></html>"""
    )


@app.get("/sector/{month_key}", response_class=HTMLResponse)
def sector_detail(month_key: str, sector: str) -> HTMLResponse:
    """Show stocks for one sector in one selected month."""
    summary = build_sector_summary()
    month = next(
        (item for item in summary["months"] if item["key"] == month_key), None
    )
    if month is None:
        raise HTTPException(status_code=404, detail="Month not found.")

    selected_sector = next(
        (item for item in month["sectors"] if item["name"] == sector), None
    )
    if selected_sector is None:
        raise HTTPException(
            status_code=404,
            detail=f"Sector '{sector}' was not found for {month['label']}.",
        )

    escaped_sector = html.escape(selected_sector["name"])
    escaped_month = html.escape(month["label"])
    stock_details_lookup = load_stock_details_lookup()
    notes_lookup = load_stock_notes()
    ignored_symbols = load_stock_ignores()
    invested_symbols = load_stock_investments()
    weekly_sections = []
    page_symbols = []
    seen_symbols = set()
    for week in reversed(selected_sector["weekly_stocks"]):
        if not week["symbols"]:
            continue
        stock_rows = []

        ordered_symbols = sorted(week["symbols"])
        for symbol in ordered_symbols:
            if symbol not in seen_symbols:
                page_symbols.append(symbol)
                seen_symbols.add(symbol)
        for symbol in ordered_symbols:
            escaped_symbol = html.escape(symbol, quote=True)
            status_classes = []
            if symbol in ignored_symbols:
                status_classes.append("ignored")
            if symbol in invested_symbols:
                status_classes.append("invested")
            saved_note = html.escape(notes_lookup.get(symbol, ""))
            row_class = "stock-row"
            if status_classes:
                row_class += " " + " ".join(status_classes)
            stock_details = stock_details_lookup.get(
                symbol, {"industry": "", "name": ""}
            )
            company_name = stock_details["name"]
            escaped_company_name = html.escape(company_name, quote=True)
            escaped_industry = html.escape(stock_details["industry"].title())
            market_cap = week["market_caps"].get(symbol, "")
            escaped_market_cap = html.escape(market_cap)
            market_cap_cell = escaped_market_cap or "<span class='market-cap-missing'>—</span>"
            ignore_checked = " checked" if symbol in ignored_symbols else ""
            invest_checked = " checked" if symbol in invested_symbols else ""
            stock_rows.append(
                f"<tr class='{row_class}' data-symbol='"
                f"{escaped_symbol}'>"
                f"<td class='symbol-code'>{_render_tradingview_link(symbol)}</td>"
                f"<td class='company-name' title='{escaped_company_name}'>"
                f"{escaped_company_name}</td>"
                f"<td class='industry-cell'>{escaped_industry}</td>"
                f"<td class='market-cap-cell'>{market_cap_cell}</td>"
                f"<td><span class='daily-indicator sector-indicator' data-symbol='{escaped_symbol}' "
                "data-exchange='NSE'>Loading…</span></td>"
                "<td class='speed-cell'><span class='speed-score'>Loading…</span></td>"
                "<td class='note-cell'><form class='stock-note-form' "
                f"data-symbol='{escaped_symbol}'>"
                f"<textarea class='stock-note-input' rows='1' "
                f"aria-label='Stock note for {escaped_symbol}' "
                "placeholder='Add a note; save blank to remove'>"
                f"{saved_note}</textarea>"
                "<button class='save-note-button' type='submit'>Save</button>"
                "<span class='note-status' aria-live='polite'></span>"
                "</form></td>"
                "<td class='ignore-cell'><div class='ignore-control'>"
                "<label><input class='stock-ignore-input' type='checkbox' "
                f"data-symbol='{escaped_symbol}'{ignore_checked}> Ignore</label>"
                "<span class='ignore-status' aria-live='polite'></span>"
                "</div></td>"
                "<td class='invest-cell'><div class='invest-control'>"
                "<label><input class='stock-invest-input' type='checkbox' "
                f"data-symbol='{escaped_symbol}'{invest_checked}> Invest</label>"
                "<span class='invest-status' aria-live='polite'></span>"
                "</div></td></tr>"
            )
        market_cap_counts = {
            label: sum(
                market_cap == label
                for market_cap in week["market_caps"].values()
            )
            for label in MARKET_CAP_LABELS.values()
        }
        market_cap_badges = "".join(
            "<span class='week-cap-count "
            f"{css_class}' title='{label}: {market_cap_counts[label]:,} "
            f"{'stock' if market_cap_counts[label] == 1 else 'stocks'}'>"
            f"<span>{short_label}</span>"
            f"<strong>{market_cap_counts[label]:,}</strong></span>"
            for label, short_label, css_class in (
                ("Large Cap", "Large", "large-cap"),
                ("Mid Cap", "Mid", "mid-cap"),
                ("Small Cap", "Small", "small-cap"),
            )
        )
        weekly_sections.append(
            "<section class='week-card'>"
            "<header class='week-card-header'><div class='week-heading-main'>"
            f"<strong>{week['label']}</strong>"
            f"<div class='week-market-caps' aria-label='Market-cap counts for "
            f"{html.escape(week['label'], quote=True)}'>{market_cap_badges}</div>"
            "</div>"
            f"<span class='week-date-summary'>{html.escape(week['date_range'])} · "
            f"{week['stock_count']} stocks</span></header>"
            "<div class='table-wrap'><table class='week-stock-table' "
            "data-indicator-sort='sector' data-indicator-endpoint='/api/daily-indicator'>"
            "<thead><tr><th scope='col'>Symbol</th>"
            "<th scope='col'>Company name</th><th scope='col'>Industry</th>"
            "<th scope='col'>Market cap</th><th scope='col'>Daily indicator</th>"
            "<th scope='col'>Speed score</th>"
            "<th scope='col'>Stock note</th><th scope='col'>Ignore</th>"
            "<th scope='col'>Invest</th></tr></thead>"
            f"<tbody>{''.join(stock_rows)}</tbody></table></div></section>"
        )
    weekly_sections_html = "".join(weekly_sections)
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b2d">
<title>{escaped_sector} · {escaped_month} | Sector Pulse</title>
<style>
:root {{ color-scheme:light; --ink:#17243a; --muted:#758198; --line:#e7ebf1;
  --mint:#c5f36b; }}
* {{ box-sizing:border-box; }}
{SITE_NAV_CSS}
body {{ margin:0; background:#f4f6fb; color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
.detail-shell {{ width:100%; max-width:1680px; margin:auto;
  padding:34px clamp(18px,3vw,48px) 60px; }}
.detail-back {{ color:#5f58c2; font-size:13px; font-weight:700; text-decoration:none; }}
.detail-hero {{ display:flex; justify-content:space-between; align-items:flex-end;
  gap:24px; margin-top:22px; padding:32px; border-radius:20px; color:white;
  background:radial-gradient(ellipse at 88% 18%,#454c82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 4px; font-size:clamp(28px,5vw,42px); line-height:1.15;
  letter-spacing:-1.3px; }}
.detail-hero p {{ margin:0; color:#c5ccdd; }}
.detail-count {{ flex:none; min-width:145px; padding:16px 20px; border:1px solid #ffffff24;
  border-radius:13px; background:#ffffff0b; text-align:center; }}
.detail-count strong {{ display:block; color:var(--mint); font-size:30px; line-height:1.1; }}
.detail-count span {{ color:#c5ccdd; font-size:11px; }}
.stock-toolbar {{ display:flex; justify-content:space-between; align-items:center;
  gap:16px; margin:24px 0 13px; }}
.stock-toolbar h2 {{ margin:0; font-size:18px; }}
.stock-toolbar p {{ margin:3px 0 0; color:var(--muted); font-size:12px; }}
.stock-search {{ width:min(300px,45vw); padding:10px 13px; border:1px solid #dfe4ed;
  border-radius:9px; outline:none; background:white; color:var(--ink); font:inherit;
  font-size:12px; }}
.stock-search:focus {{ border-color:#9289ed; box-shadow:0 0 0 3px #7569ed1c; }}
.stock-toolbar-actions {{ display:flex; align-items:center; gap:8px; }}
.stock-toolbar .copy-symbol-button {{ width:auto; height:38px; gap:7px; padding:0 11px;
  border-color:#dfe4ed; color:#5148b5; background:white; font:inherit;
  font-size:12px; font-weight:700; white-space:nowrap; }}
.stock-toolbar .copy-symbol-button:hover {{ border-color:#9289ed; background:#f7f6ff; }}
.week-grid {{ display:flex; flex-direction:column; gap:16px; margin-bottom:18px; }}
.week-card {{ width:100%; min-width:0; padding:18px 20px;
  border:1px solid #dce2ed; border-radius:14px;
  background:white; box-shadow:0 5px 16px #25334b0a; }}
.week-card[hidden] {{ display:none; }}
.week-card-header {{ display:flex; justify-content:space-between; align-items:center;
  flex-wrap:wrap; gap:10px; margin-bottom:13px; }}
.week-heading-main {{ display:flex; align-items:center; flex-wrap:wrap; gap:10px; }}
.week-heading-main>strong {{ color:#293750; font-size:15px; }}
.week-date-summary {{ color:var(--muted); font-size:12px; }}
.week-market-caps {{ display:flex; flex-wrap:wrap; gap:5px; }}
.week-cap-count {{ display:inline-flex; align-items:center; gap:4px;
  padding:3px 7px; border:1px solid #e0e5ee; border-radius:999px;
  color:#56637a; background:#f8f9fc; font-size:9px; line-height:1.2;
  white-space:nowrap; }}
.week-cap-count strong {{ font-size:10px; }}
.week-cap-count.large-cap {{ border-color:#d6d0ff; color:#5144b8; background:#f4f2ff; }}
.week-cap-count.mid-cap {{ border-color:#cce3f6; color:#28638b; background:#f0f8ff; }}
.week-cap-count.small-cap {{ border-color:#cee8d8; color:#32734a; background:#f1faf4; }}
.table-wrap {{ width:100%; overflow-x:auto; border:1px solid var(--line);
  border-radius:11px; }}
.week-stock-table {{ width:100%; min-width:1500px; table-layout:fixed;
  border-collapse:collapse; text-align:left; }}
.week-stock-table th {{ padding:12px 16px; color:#66728a; background:#f7f8fc;
  font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
.week-stock-table th:nth-child(1) {{ width:12%; }}
.week-stock-table th:nth-child(2) {{ width:14%; }}
.week-stock-table th:nth-child(3) {{ width:10%; }}
.week-stock-table th:nth-child(4) {{ width:8%; }}
.week-stock-table th:nth-child(5) {{ width:12%; }}
.week-stock-table th:nth-child(6) {{ width:9%; }}
.week-stock-table th:nth-child(7) {{ width:21%; }}
.week-stock-table th:nth-child(8),.week-stock-table th:nth-child(9) {{ width:7%; }}
.week-stock-table th:first-child {{ position:sticky; left:0; z-index:2; }}
.week-stock-table td {{ padding:5px 10px; border-top:1px solid #edf0f5;
  color:#44516a; font-size:13px; vertical-align:middle; }}
.week-stock-table tbody tr:hover {{ background:#fafaff; }}
.week-stock-table .symbol-code {{ width:12%; color:#25334b;
  position:sticky; left:0; z-index:1; background:white;
  font:750 16px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.week-stock-table .symbol-code a {{ color:inherit; text-decoration:none; }}
.week-stock-table .symbol-code a:hover {{ color:#5549cb; text-decoration:underline; }}
.week-stock-table .company-name {{ width:14%; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; }}
.week-stock-table .industry-cell {{ width:10%; }}
.market-cap-cell {{ width:8%; color:#44516a; white-space:nowrap; }}
.market-cap-missing {{ color:#9aa3b5; }}
.sector-indicator {{ display:block; min-width:140px; color:#25364c; font-size:11px; font-weight:800; }}
.sector-indicator small {{ display:block; color:#526078; font-size:10px; font-weight:400; }}
.sector-indicator.unavailable {{ color:#a24444; }}
.speed-score {{ display:block; color:#25364c; font-size:15px; font-weight:800; cursor:help; }}
.speed-score small {{ display:block; color:#526078; font-size:10px; font-weight:400; }}
.note-cell {{ width:30%; min-width:360px; }}
.stock-note-form {{ display:grid; grid-template-columns:minmax(0,1fr) auto;
  align-items:center; gap:5px; }}
.stock-note-input {{ min-height:38px; width:100%; resize:vertical; padding:5px 8px;
  border:1px solid #dce2ed; border-radius:9px; outline:none; color:var(--ink);
  background:#fcfdff; font:inherit; font-size:12px; line-height:1.35; }}
.stock-note-input:focus {{ border-color:#9c94ef; box-shadow:0 0 0 3px #7569ed1c; }}
.save-note-button {{ padding:6px 8px; border:1px solid #c9c4f4;
  border-radius:8px; color:#5148b5; background:#f7f6ff; font:inherit;
  font-size:10px; font-weight:700; cursor:pointer; }}
.save-note-button:hover {{ border-color:#9289ed; background:#eeecff; }}
.save-note-button:disabled {{ cursor:wait; opacity:.65; }}
.note-status {{ grid-column:1/-1; min-height:11px; color:#32734a; font-size:9px; }}
.note-status:empty {{ display:none; }}
.note-status.error {{ color:#b33d45; }}
.ignore-cell,.invest-cell {{ width:7%; min-width:84px; }}
.ignore-control,.invest-control {{ position:relative; display:flex; min-height:38px;
  flex-direction:column; justify-content:center; align-items:center; }}
.ignore-control label,.invest-control label {{ display:inline-flex; align-items:center; gap:6px;
  color:#56637a; font-size:11px; font-weight:700; cursor:pointer; }}
.stock-ignore-input,.stock-invest-input {{ width:15px; height:15px;
  accent-color:#6558e8; cursor:pointer; }}
.stock-invest-input {{ accent-color:#318354; }}
.stock-ignore-input:disabled,.stock-invest-input:disabled {{ cursor:wait; }}
.ignore-status,.invest-status {{ position:absolute; right:0; bottom:0; left:0;
  height:11px; color:#32734a; font-size:9px; line-height:11px; text-align:center; }}
.ignore-status.error,.invest-status.error {{ color:#b33d45; }}
.stock-row.sector-green td {{ background:#d8f5df; }}
.stock-row.sector-red td {{ background:#fbd9d9; }}
.stock-row.sector-yellow td {{ background:#ffe97a; }}
.stock-row.sector-light-yellow td {{ background:#fff8cc; }}
.stock-row[hidden] {{ display:none; }}
.no-results {{ display:none; padding:28px; border:1px dashed #d9deea;
  border-radius:12px; color:var(--muted); background:white; text-align:center; }}
.no-results.visible {{ display:block; }}
.detail-footer {{ margin-top:20px; color:#8b95a8; font-size:11px; }}
@media(max-width:600px) {{ .detail-shell {{ padding:20px 14px 40px; }}
  .detail-hero {{ align-items:flex-start; flex-direction:column; padding:24px 21px; }}
  .detail-count {{ width:100%; text-align:left; }} .stock-toolbar {{ align-items:stretch;
  flex-direction:column; }} .stock-toolbar-actions {{ width:100%; }}
  .stock-search {{ width:100%; }}
  .week-card {{ padding:13px 10px; }} .week-stock-table th,
  .week-stock-table td {{ padding:5px 8px; font-size:11px; }}
  .week-stock-table .symbol-code {{ font-size:15px; }} }}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="detail-shell">
{_render_primary_navigation("dashboard")}
<header class="detail-hero"><div><span class="eyebrow">MONTHLY SECTOR STOCKS</span>
<h1>{escaped_sector}</h1>
<p>Stocks selected in {escaped_month}</p></div>
<div class="detail-count"><strong>{len(selected_sector['symbols']):,}</strong>
<span>distinct stocks</span></div></header>
<section class="stock-toolbar"><div><h2>Selected stocks</h2>
<p>Showing {escaped_sector} stocks from {escaped_month}, newest week first.
Each week sorts by daily indicator as results load; sorting pauses while a row is focused.</p></div>
<div class="stock-toolbar-actions">
{render_copy_button(",".join(page_symbols), label="Copy buy and strong buy symbols", text="Copy symbols")}
<input id="stock-search" class="stock-search" type="search"
placeholder="Search symbols..." aria-label="Search stock symbols"></div></section>
<section id="week-grid" class="week-grid" aria-label="Weekly stocks in {escaped_sector}, {escaped_month}">
{weekly_sections_html}</section>
<p id="no-results" class="no-results">No matching stocks found.</p>
<p class="detail-footer">Daily indicators use the latest available daily data, which can be delayed
and may change during market hours. Current indicators are shown even for past weeks;
they are not buy or sell recommendations.</p>
<footer class="detail-footer">Notes, ignored stocks, and invested stocks are stored in the
Stock Notes, Ignored Stocks, and Invested Stocks worksheets. Ignore and Invest are mutually
exclusive; clear a note and save to remove it.</footer>
</main>
<script>
const search = document.getElementById("stock-search");
const rows = Array.from(document.querySelectorAll(".stock-row"));
const weeks = Array.from(document.querySelectorAll(".week-card"));
const noResults = document.getElementById("no-results");
const sectorCopyButton = document.querySelector(".stock-toolbar .copy-symbol-button");
if (sectorCopyButton) {{
  sectorCopyButton.addEventListener("click", event => {{
    const symbols = [...new Set([...document.querySelectorAll("#week-grid .stock-row")]
      .filter(row => ["BUY", "STRONG_BUY"].includes(row.dataset.indicatorStatus))
      .map(row => row.dataset.symbol))];
    if (!symbols.length) {{
      event.stopPropagation();
      sectorCopyButton.nextElementSibling.textContent = "No buy signals";
      return;
    }}
    sectorCopyButton.dataset.copySymbol = symbols.join(",");
  }});
}}
search.addEventListener("input", () => {{
  const query = search.value.trim().toUpperCase();
  let visibleCount = 0;
  for (const row of rows) {{
    const matches = row.dataset.symbol.includes(query);
    row.hidden = !matches;
    if (matches) visibleCount += 1;
  }}
  for (const week of weeks) {{
    week.hidden = !week.querySelector(".stock-row:not([hidden])");
  }}
  noResults.classList.toggle("visible", query !== "" && visibleCount === 0);
}});

for (const form of document.querySelectorAll(".stock-note-form")) {{
  form.addEventListener("submit", async event => {{
    event.preventDefault();
    const button = form.querySelector(".save-note-button");
    const status = form.querySelector(".note-status");
    const note = form.querySelector(".stock-note-input").value;
    status.textContent = "Saving...";
    status.classList.remove("error");
    button.disabled = true;
    try {{
      const response = await fetch("/api/stock-notes", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ symbol: form.dataset.symbol, note }})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "The note could not be saved.");
      status.textContent = result.removed
        ? "Note removed from workbook."
        : "Saved to ticker-master-data.xlsx.";
    }} catch (error) {{
      status.textContent = `Save failed: ${{error.message}}`;
      status.classList.add("error");
    }} finally {{
      button.disabled = false;
    }}
  }});
}}

async function saveStockStatus(checkbox, statusClass, endpoint, payloadKey, successText) {{
    const row = checkbox.closest(".stock-row");
    const ignoreCheckbox = row.querySelector(".stock-ignore-input");
    const investCheckbox = row.querySelector(".stock-invest-input");
    const status = row.querySelector(statusClass);
    const checked = checkbox.checked;
    status.textContent = "Saving...";
    status.classList.remove("error");
    ignoreCheckbox.disabled = true;
    investCheckbox.disabled = true;
    try {{
      const response = await fetch(endpoint, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{
          symbol: checkbox.dataset.symbol,
          [payloadKey]: checked
        }})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Stock status could not be saved.");
      ignoreCheckbox.checked = result.ignored;
      investCheckbox.checked = result.invested;
      row.classList.toggle("ignored", result.ignored);
      row.classList.toggle("invested", result.invested);
      status.textContent = result[payloadKey] ? successText : "Status removed";
    }} catch (error) {{
      checkbox.checked = !checked;
      status.textContent = `Save failed: ${{error.message}}`;
      status.classList.add("error");
    }} finally {{
      ignoreCheckbox.disabled = false;
      investCheckbox.disabled = false;
    }}
}}

for (const checkbox of document.querySelectorAll(".stock-ignore-input")) {{
  checkbox.addEventListener("change", async () => {{
    await saveStockStatus(
      checkbox, ".ignore-status", "/api/stock-ignores", "ignored", "Ignored"
    );
  }});
}}

for (const checkbox of document.querySelectorAll(".stock-invest-input")) {{
  checkbox.addEventListener("change", async () => {{
    await saveStockStatus(
      checkbox, ".invest-status", "/api/stock-investments", "invested", "Invested"
    );
  }});
}}
</script>{DAILY_INDICATOR_SCRIPT}{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


if __name__ == "__main__":
    print(f"Starting sector dashboard at {APP_URL}")
    threading.Timer(1.0, lambda: webbrowser.open(APP_URL)).start()
    uvicorn.run(app, host=APP_HOST, port=APP_PORT)