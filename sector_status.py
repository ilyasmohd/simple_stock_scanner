"""FastAPI dashboard for monthly sector representation in the backtest CSV."""

from __future__ import annotations

import html
import math
import os
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from kiteconnect.exceptions import KiteException, TokenException
from openpyxl import load_workbook
from pydantic import BaseModel
from symbol_copy import SYMBOL_COPY_CSS, SYMBOL_COPY_SCRIPT, render_copy_button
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
REQUIRED_COLUMNS = {"Date", "Symbol", "Sector"}
NOTES_SHEET_NAME = "Stock Notes"
IGNORED_SHEET_NAME = "Ignored Stocks"
INVESTED_SHEET_NAME = "Invested Stocks"
NON_STOCK_SHEET_NAMES = {
    NOTES_SHEET_NAME,
    IGNORED_SHEET_NAME,
    INVESTED_SHEET_NAME,
}
MARKET_CAP_LABELS = {
    "largecap": "Large Cap",
    "midcap": "Mid Cap",
    "smallcap": "Small Cap",
}
MARKET_CAP_SORT_ORDER = {"large cap": 0, "mid cap": 1, "small cap": 2}

app = FastAPI(title="Sector Status Dashboard")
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
    """Load symbol-to-industry and company-name mappings from stock sheets."""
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
            in {"Symbol", "Industry", "Name"},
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
        normalized_worksheets.append(worksheet[["Symbol", "Industry", "Name"]])

    stock_rows = pd.concat(normalized_worksheets, ignore_index=True)
    stock_rows["Symbol"] = stock_rows["Symbol"].fillna("").str.strip().str.upper()
    for column in ("Industry", "Name"):
        stock_rows[column] = stock_rows[column].fillna("").str.strip()
    stock_rows = stock_rows[stock_rows["Symbol"].ne("")].drop_duplicates(
        "Symbol", keep="first"
    )
    return {
        row.Symbol: {"industry": row.Industry, "name": row.Name}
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
<header class="topbar"><div class="brand"><span class="brand-mark">S</span>
<span>STOCK SCANNER <span style="color:#9099ab">/ SECTOR PULSE</span></span></div>
<div class="actions"><a class="weekly-button" href="{ZERODHA_PORTFOLIO_PATH}">
Zerodha Portfolio</a>
<a class="weekly-button" href="/short-listed-stocks">
Short Listed Stocks</a><a class="weekly-button" href="/weekly-sector-rankings">
Weekly Sector Rankings</a><a class="refresh" href="/">Refresh data</a></div></header>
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


def _render_zerodha_holding(
    holding: dict[str, Any],
    sector: str,
    details: dict[str, str],
) -> tuple[str, float | None, float | None]:
    """Render one Kite holding row and return its cost and P&L."""
    symbol = str(holding.get("tradingsymbol") or "").strip().upper()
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
        holdings = get_kite_client().holdings()
    except TokenException:
        return RedirectResponse("/login", status_code=303)
    except KiteException as error:
        return HTMLResponse(
            "<!doctype html><html lang='en'><meta charset='utf-8'>"
            "<title>Zerodha Portfolio</title><body><main>"
            "<h1>Unable to load Zerodha holdings</h1>"
            f"<p>{html.escape(str(error), quote=True)}</p>"
            "<a href='/login'>Refresh Zerodha login</a>"
            "</main></body></html>",
            status_code=502,
        )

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
            ).get("sector", "Unknown").casefold(),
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
            classifications.get(symbol, {}).get("sector", ""),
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
            "<tr><td class='empty' colspan='7'>No active delivery holdings found.</td></tr>"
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
:root {{ --ink:#17243a; --muted:#758198; --line:#e7ebf1; --accent:#6558e8;
  --mint:#c5f36b; --paper:#f4f6fb; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; color:var(--ink); background:var(--paper);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.shell {{ max-width:1500px; margin:auto; padding:28px clamp(16px,3vw,42px) 55px; }}
.topbar {{ display:flex; justify-content:space-between; align-items:center; gap:16px; }}
.brand {{ display:flex; align-items:center; gap:10px; font-size:12px; font-weight:800; }}
.brand-mark {{ display:grid; width:35px; height:35px; place-items:center;
  border-radius:11px; color:var(--mint); background:var(--ink); }}
.back {{ color:#5f58c2; font-size:12px; font-weight:750; text-decoration:none; }}
.hero {{ display:flex; justify-content:space-between; align-items:flex-end; gap:24px;
  margin:23px 0 17px; padding:29px 32px; border-radius:19px; color:white;
  background:radial-gradient(ellipse at 87% 14%,#414b82 0,transparent 38%),#101b2d;
  box-shadow:0 16px 38px #1926441f; }}
.eyebrow {{ color:#b3bad0; font-size:10px; font-weight:800; letter-spacing:1.5px; }}
h1 {{ margin:6px 0 8px; font-size:clamp(28px,4vw,39px); line-height:1.15; }}
.hero p {{ margin:0; color:#c5ccdd; }}
.count {{ min-width:140px; padding:13px 18px; border:1px solid #ffffff24;
  border-radius:13px; background:#ffffff0b; text-align:center; }}
.count strong {{ display:block; color:var(--mint); font-size:28px; line-height:1.1; }}
.count span {{ color:#c5ccdd; font-size:11px; }}
.metrics {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-bottom:18px; }}
.metric {{ padding:14px 17px; border:1px solid var(--line); border-radius:13px; background:white; }}
.metric span {{ display:block; color:var(--muted); font-size:11px; }}
.metric strong {{ display:block; margin-top:3px; font-size:19px; }}
.metric strong.profit {{ color:#26814a; }} .metric strong.loss {{ color:#c04848; }}
.note {{ margin:0 0 12px; color:var(--muted); font-size:11px; }}
.table-wrap {{ overflow-x:auto; border:1px solid var(--line); border-radius:14px;
  background:white; box-shadow:0 6px 18px #25334b08; }}
table {{ width:100%; min-width:1080px; border-collapse:collapse; text-align:left; }}
th {{ padding:13px 14px; color:#758198; background:#f8f9fc; font-size:10px;
  font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
td {{ padding:13px 14px; border-top:1px solid #edf0f5; color:#44516a; vertical-align:middle; }}
tbody tr:hover {{ background:#fbfcff; }}
.symbol {{ min-width:105px; font:750 14px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.symbol a {{ color:#293750; text-decoration:none; }}
.symbol a:hover {{ color:var(--accent); text-decoration:underline; }}
.company {{ min-width:175px; font-weight:650; }}
.buy-date,.quantity {{ color:var(--muted); font-size:10px; white-space:nowrap; }}
.pnl-badge {{ display:inline-flex; margin-right:7px; padding:4px 8px; border:1px solid;
  border-radius:999px; font-size:9px; font-weight:800; white-space:nowrap; }}
.pnl-badge.profit {{ border-color:#cce8d6; color:#277947; background:#eff9f2; }}
.pnl-badge.loss {{ border-color:#f0d2d2; color:#b53d44; background:#fff3f3; }}
.pnl-badge.even,.pnl-badge.unavailable {{ border-color:#e0e5ee; color:#69758c; background:#f7f8fc; }}
.pnl-value,.invested-value {{ color:#293750; font-size:12px; white-space:nowrap; }}
.pnl-value.profit {{ color:#26814a; }} .pnl-value.loss {{ color:#c04848; }}
.quantity {{ display:block; margin-top:3px; }}
.empty {{ padding:35px; color:var(--muted); text-align:center; }}
.footer {{ margin-top:12px; color:#8791a5; font-size:10px; }}
@media(max-width:650px) {{
  .shell {{ padding:19px 13px 38px; }}
  .hero {{ align-items:flex-start; flex-direction:column; padding:23px 19px; }}
  .count {{ width:100%; text-align:left; }}
  .metrics {{ grid-template-columns:1fr; gap:8px; }}
}}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="shell">
<header class="topbar"><div class="brand"><span class="brand-mark">S</span>
STOCK SCANNER <span style="color:#9099ab">/ ZERODHA PORTFOLIO</span></div>
<a class="back" href="/">← Back to dashboard</a></header>
<section class="hero"><div><span class="eyebrow">LIVE DELIVERY HOLDINGS</span>
<h1>Your Zerodha portfolio</h1>
<p>Symbols and account values from Kite, enriched with your scanner's company and sector data.</p>
</div><div class="count"><strong>{len(active_holdings):,}</strong><span>active holdings</span></div></section>
<section class="metrics" aria-label="Portfolio summary">
<div class="metric"><span>Invested amount</span><strong>{invested_display}</strong></div>
<div class="metric"><span>Net profit / loss</span>
<strong class="{pnl_class}">{pnl_display}</strong></div>
<div class="metric"><span>Stocks in profit</span><strong>{profit_count:,}</strong></div>
</section>
<p class="note">Buy dates are not included in Zerodha's holdings response. Invested amount is
average price multiplied by active quantity.</p>
<div class="table-wrap"><table><thead><tr>
<th scope="col">Symbol</th><th scope="col">Name</th><th scope="col">Sector</th>
<th scope="col">Industry</th><th scope="col">Buy date</th>
<th scope="col">Profit / loss</th><th scope="col">Invested amount</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<footer class="footer">Holdings and P&amp;L are returned by Zerodha Kite. Names, sectors and industries
are matched from the local stock master and latest scan data.</footer>
</main>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


@app.get("/api/sector-summary")
def sector_summary_api() -> JSONResponse:
    """Expose the same monthly rankings as JSON for integrations."""
    return JSONResponse(content=build_sector_summary())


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
    notes_lookup = load_stock_notes()
    ordered_symbols = sorted(
        invested_symbols,
        key=lambda symbol: (
            details_lookup.get(symbol, {}).get("sector", "Unknown").casefold(),
            symbol,
        ),
    )
    rows = []
    for symbol in ordered_symbols:
        details = details_lookup.get(symbol, {})
        sector = details.get("sector", "")
        market_cap = details.get("market_cap", "")
        cap_class = market_cap.casefold().replace(" ", "-")
        escaped_symbol = html.escape(symbol, quote=True)
        escaped_sector = html.escape(sector) if sector else "—"
        escaped_market_cap = html.escape(market_cap) if market_cap else "—"
        saved_note = html.escape(notes_lookup.get(symbol, ""))
        rows.append(
            f"<tr class='investment-row' data-symbol='{escaped_symbol}'>"
            f"<td class='investment-symbol'>{_render_tradingview_link(symbol)}</td>"
            f"<td class='investment-sector'>{escaped_sector}</td>"
            "<td class='investment-market-cap'>"
            f"<span class='market-cap-pill {cap_class}'>"
            f"{escaped_market_cap}</span></td>"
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
    rows_html = "".join(rows)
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
body {{ margin:0; background:var(--paper); color:var(--ink);
  font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
a {{ color:inherit; }}
.invest-shell {{ width:100%; max-width:1420px; margin:auto;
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
.investment-table-wrap {{ overflow-x:auto; border:1px solid var(--line);
  border-radius:14px; background:white; box-shadow:0 6px 18px #25334b08; }}
.investment-table {{ width:100%; min-width:900px; border-collapse:collapse; text-align:left; }}
.investment-table th {{ padding:13px 15px; color:#758198; background:#f8f9fc;
  font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
.investment-table td {{ padding:12px 15px; border-top:1px solid #edf0f5;
  color:#44516a; vertical-align:middle; }}
.investment-symbol {{ width:13%; font:750 15px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.investment-symbol a {{ color:#293750; text-decoration:none; }}
.investment-symbol a:hover {{ color:var(--accent); text-decoration:underline; }}
.investment-sector {{ width:18%; font-weight:700; }}
.investment-market-cap {{ width:14%; }}
.market-cap-pill {{ display:inline-flex; padding:5px 9px; border:1px solid #dfe4ed;
  border-radius:999px; color:#64718a; background:#f7f8fc; font-size:10px;
  font-weight:750; white-space:nowrap; }}
.market-cap-pill.large-cap {{ border-color:#d6d0ff; color:#5144b8; background:#f4f2ff; }}
.market-cap-pill.mid-cap {{ border-color:#cce3f6; color:#28638b; background:#f0f8ff; }}
.market-cap-pill.small-cap {{ border-color:#cee8d8; color:#32734a; background:#f1faf4; }}
.investment-notes {{ min-width:350px; }}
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
<header class="invest-topbar"><div class="invest-brand"><span class="brand-mark">S</span>
STOCK SCANNER <span style="color:#9099ab">/ INVESTED STOCKS</span></div>
<a class="invest-back" href="/">← Back to dashboard</a></header>
<section class="invest-hero"><div><span class="invest-eyebrow">YOUR SELECTED STOCKS</span>
<h1>Invested stocks</h1>
<p>One place to review your selected stocks across sectors, update notes, or remove an investment.</p>
</div><div class="invest-total"><strong id="invested-count">{len(ordered_symbols):,}</strong>
<span>Short Listed stocks</span></div></section>
<section class="invest-toolbar"><div><h2>Investment list</h2>
<p>Sector and market cap reflect each stock's latest classified scan.</p></div></section>
<div id="investment-table-wrap" class="investment-table-wrap"{table_hidden}>
<table class="investment-table"><thead><tr>
<th scope="col">Symbol</th><th scope="col">Sector</th><th scope="col">Market cap</th>
<th scope="col">Notes</th><th scope="col">Invest</th></tr></thead>
<tbody>{rows_html}</tbody></table></div>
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
        row.remove();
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
</script>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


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
<header class="weekly-topbar"><div class="weekly-brand"><span class="brand-mark">S</span>
STOCK SCANNER <span style="color:#9099ab">/ WEEKLY RANKINGS</span></div>
<a class="weekly-back" href="/">← Monthly dashboard</a></header>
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
    for week in reversed(selected_sector["weekly_stocks"]):
        if not week["symbols"]:
            continue
        stock_rows = []

        def stock_sort_key(symbol: str) -> tuple[int, bool, str, int, str]:
            details = stock_details_lookup.get(symbol, {})
            industry = str(details.get("industry") or "").strip()
            market_cap = str(week["market_caps"].get(symbol) or "").strip().casefold()
            return (
                0 if symbol in invested_symbols else (
                    2 if symbol in ignored_symbols else 1
                ),
                not bool(industry),
                industry.casefold(),
                MARKET_CAP_SORT_ORDER.get(market_cap, 3),
                symbol,
            )

        ordered_symbols = sorted(
            week["symbols"],
            key=stock_sort_key,
        )
        for symbol in ordered_symbols:
            escaped_symbol = html.escape(symbol, quote=True)
            status_classes = []
            if symbol in ignored_symbols:
                status_classes.append("ignored")
            if symbol in invested_symbols:
                status_classes.append("invested")
            saved_note = html.escape(notes_lookup.get(symbol, ""))
            if saved_note.strip() and not status_classes:
                status_classes.append("has-note")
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
            "<div class='table-wrap'><table class='week-stock-table'>"
            "<thead><tr><th scope='col'>Symbol</th>"
            "<th scope='col'>Company name</th><th scope='col'>Industry</th>"
            "<th scope='col'>Market cap</th>"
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
.week-stock-table {{ width:100%; min-width:1240px; table-layout:fixed;
  border-collapse:collapse; text-align:left; }}
.week-stock-table th {{ padding:12px 16px; color:#66728a; background:#f7f8fc;
  font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
.week-stock-table th:nth-child(1) {{ width:14%; }}
.week-stock-table th:nth-child(2) {{ width:17%; }}
.week-stock-table th:nth-child(3) {{ width:12%; }}
.week-stock-table th:nth-child(4) {{ width:9%; }}
.week-stock-table th:nth-child(5) {{ width:34%; }}
.week-stock-table th:nth-child(6),.week-stock-table th:nth-child(7) {{ width:7%; }}
.week-stock-table th:first-child {{ position:sticky; left:0; z-index:2; }}
.week-stock-table td {{ padding:5px 10px; border-top:1px solid #edf0f5;
  color:#44516a; font-size:13px; vertical-align:middle; }}
.week-stock-table tbody tr:hover {{ background:#fafaff; }}
.week-stock-table .symbol-code {{ width:14%; color:#25334b;
  position:sticky; left:0; z-index:1; background:white;
  font:750 16px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.week-stock-table .symbol-code a {{ color:inherit; text-decoration:none; }}
.week-stock-table .symbol-code a:hover {{ color:#5549cb; text-decoration:underline; }}
.week-stock-table .company-name {{ width:17%; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; }}
.week-stock-table .industry-cell {{ width:12%; }}
.market-cap-cell {{ width:9%; color:#44516a; white-space:nowrap; }}
.market-cap-missing {{ color:#9aa3b5; }}
.note-cell {{ width:34%; min-width:360px; }}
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
.stock-row.ignored td {{ color:#8892a4; background:#eceff4; }}
.stock-row.ignored .symbol-code {{ background:#eceff4; }}
.stock-row.ignored .symbol-code a,.stock-row.ignored .company-name {{
  color:#8892a4; }}
.stock-row.ignored .market-cap-cell,.stock-row.ignored .industry-cell {{
  color:#8892a4; }}
.stock-row.ignored .stock-note-input {{ color:#8892a4; background:#f1f3f6; }}
.stock-row.has-note td {{ background:#fff8e8; }}
.stock-row.has-note .symbol-code {{ background:#fff8e8; }}
.stock-row.has-note .stock-note-input {{ border-color:#e8c66c; background:#fffdf6; }}
.stock-row.invested td {{ background:#f1faf4; }}
.stock-row.invested .symbol-code {{ background:#f1faf4; }}
.stock-row.invested .symbol-code a,.stock-row.invested .company-name {{
  color:#32734a; }}
.stock-row.invested .stock-note-input {{ background:#fbfefc; }}
.stock-row[hidden] {{ display:none; }}
.no-results {{ display:none; padding:28px; border:1px dashed #d9deea;
  border-radius:12px; color:var(--muted); background:white; text-align:center; }}
.no-results.visible {{ display:block; }}
.detail-footer {{ margin-top:20px; color:#8b95a8; font-size:11px; }}
@media(max-width:600px) {{ .detail-shell {{ padding:20px 14px 40px; }}
  .detail-hero {{ align-items:flex-start; flex-direction:column; padding:24px 21px; }}
  .detail-count {{ width:100%; text-align:left; }} .stock-toolbar {{ align-items:stretch;
  flex-direction:column; }} .stock-search {{ width:100%; }}
  .week-card {{ padding:13px 10px; }} .week-stock-table th,
  .week-stock-table td {{ padding:5px 8px; font-size:11px; }}
  .week-stock-table .symbol-code {{ font-size:15px; }} }}
{SYMBOL_COPY_CSS}
</style></head>
<body><main class="detail-shell">
<a class="detail-back" href="/">← Back to sector dashboard</a>
<header class="detail-hero"><div><span class="eyebrow">MONTHLY SECTOR STOCKS</span>
<h1>{escaped_sector}</h1>
<p>Stocks selected in {escaped_month}</p></div>
<div class="detail-count"><strong>{len(selected_sector['symbols']):,}</strong>
<span>distinct stocks</span></div></header>
<section class="stock-toolbar"><div><h2>Selected stocks</h2>
<p>Showing {escaped_sector} stocks from {escaped_month}, newest week first.</p></div>
<input id="stock-search" class="stock-search" type="search"
placeholder="Search symbols..." aria-label="Search stock symbols"></section>
<section id="week-grid" class="week-grid" aria-label="Weekly stocks in {escaped_sector}, {escaped_month}">
{weekly_sections_html}</section>
<p id="no-results" class="no-results">No matching stocks found.</p>
<footer class="detail-footer">Notes, ignored stocks, and invested stocks are stored in the
Stock Notes, Ignored Stocks, and Invested Stocks worksheets. Ignore and Invest are mutually
exclusive; clear a note and save to remove it.</footer>
</main>
<script>
const search = document.getElementById("stock-search");
const rows = Array.from(document.querySelectorAll(".stock-row"));
const weeks = Array.from(document.querySelectorAll(".week-card"));
const noResults = document.getElementById("no-results");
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
  const row = form.closest(".stock-row");
  const noteInput = form.querySelector(".stock-note-input");
  const updateNoteHighlight = () => {{
    const hasNote = noteInput.value.trim() !== "";
    const hasStatus = row.querySelector(".stock-ignore-input").checked
      || row.querySelector(".stock-invest-input").checked;
    row.classList.toggle("has-note", hasNote && !hasStatus);
  }};
  noteInput.addEventListener("input", updateNoteHighlight);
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
      updateNoteHighlight();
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
      row.classList.toggle(
        "has-note",
        row.querySelector(".stock-note-input").value.trim() !== ""
          && !result.ignored && !result.invested
      );
      status.textContent = result[payloadKey] ? successText : "Status removed";
    }} catch (error) {{
      checkbox.checked = !checked;
      row.classList.toggle(
        "has-note",
        row.querySelector(".stock-note-input").value.trim() !== ""
          && !ignoreCheckbox.checked && !investCheckbox.checked
      );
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
</script>{SYMBOL_COPY_SCRIPT}</body></html>"""
    )


if __name__ == "__main__":
    print(f"Starting sector dashboard at {APP_URL}")
    threading.Timer(1.0, lambda: webbrowser.open(APP_URL)).start()
    uvicorn.run(app, host=APP_HOST, port=APP_PORT)