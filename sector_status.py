"""FastAPI dashboard for monthly sector representation in the backtest CSV."""

from __future__ import annotations

import html
import threading
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse


APP_HOST = "127.0.0.1"
APP_PORT = 8001
APP_URL = f"http://{APP_HOST}:{APP_PORT}"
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

app = FastAPI(title="Sector Status Dashboard")


def _render_tradingview_link(symbol: str, css_class: str = "") -> str:
    """Render a stock symbol linked to its NSE TradingView chart."""
    escaped_symbol = html.escape(symbol, quote=True)
    class_attribute = f" class='{css_class}'" if css_class else ""
    tradingview_symbol = quote(f"NSE:{symbol}", safe="")
    return (
        f"<a{class_attribute} "
        f"href='https://www.tradingview.com/chart/?symbol={tradingview_symbol}' "
        "target='_blank' rel='noopener noreferrer' "
        f"aria-label='Open {escaped_symbol} chart on TradingView'>"
        f"{escaped_symbol}</a>"
    )


def build_sector_summary(csv_path: Path = CSV_PATH) -> dict[str, Any]:
    """Rank sectors by distinct symbols for the latest three data months."""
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
        _month=parsed_dates.dt.to_period("M"),
        _week=parsed_dates.dt.to_period("W-SUN"),
        Symbol=normalized_symbols,
        Sector=normalized_sectors,
    )
    invalid_symbol_rows = data["Symbol"].isna() | data["Symbol"].eq("")
    invalid_symbol_count = int(invalid_symbol_rows.sum())
    if invalid_symbol_count:
        raise ValueError(
            f"The backtest CSV contains {invalid_symbol_count} row(s) without a symbol."
        )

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
        weekly_stocks.append(
            {
                "number": week_number,
                "label": f"Week {week_number}",
                "date_range": _week_date_range(month, week),
                "stock_count": len(symbols),
                "symbols": symbols,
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


def load_industry_lookup(
    masterdata_path: Path = MASTERDATA_PATH,
) -> dict[str, str]:
    """Load symbol-to-industry mappings from every master-data worksheet."""
    worksheets = pd.read_excel(
        masterdata_path,
        sheet_name=None,
        usecols=["Symbol", "Industry"],
        dtype="string",
    )
    industry_rows = pd.concat(worksheets.values(), ignore_index=True)
    industry_rows["Symbol"] = (
        industry_rows["Symbol"].fillna("").str.strip().str.upper()
    )
    industry_rows["Industry"] = (
        industry_rows["Industry"].fillna("").str.strip()
    )
    industry_rows = industry_rows[industry_rows["Symbol"].ne("")].drop_duplicates(
        "Symbol", keep="first"
    )
    return dict(zip(industry_rows["Symbol"], industry_rows["Industry"]))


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
            _render_tradingview_link(symbol, "ticker-chip")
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
        rows.append(
            "<tr class='weekly-rank-row'>"
            f"<td class='weekly-rank'>{sector['rank']:02}</td>"
            "<td class='weekly-sector'>"
            f"<a href='{detail_url}'>{html.escape(sector['name'])}</a></td>"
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
        "<thead><tr><th>Rank</th><th>Sector</th><th>Stocks</th>"
        "<th>Relative size</th><th>Share</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        "</article>"
    )


def _render_weekly_month(month: dict[str, Any]) -> str:
    """Render a month's populated weekly rankings, newest week first."""
    week_cards = "".join(
        _render_weekly_leaderboard(month, week)
        for week in reversed(month["weekly_rankings"])
    )
    if not week_cards:
        week_cards = (
            "<p class='weekly-empty'>No classified stocks were recorded this month.</p>"
        )
    return (
        f"<section class='weekly-month' id='weekly-month-{month['key']}'>"
        f"<header class='weekly-month-heading'><h2>{month['label']}</h2>"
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
  text-decoration:none; }}
.ticker-chip:hover {{ border-color:#c8c4f5; color:#5549cb; }}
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
</style></head>
<body><main class="shell">
<header class="topbar"><div class="brand"><span class="brand-mark">S</span>
<span>STOCK SCANNER <span style="color:#9099ab">/ SECTOR PULSE</span></span></div>
<div class="actions"><a class="weekly-button" href="/weekly-sector-rankings">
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
</main></body></html>"""
    )


@app.get("/api/sector-summary")
def sector_summary_api() -> JSONResponse:
    """Expose the same monthly rankings as JSON for integrations."""
    return JSONResponse(content=build_sector_summary())


@app.get("/weekly-sector-rankings", response_class=HTMLResponse)
def weekly_sector_rankings() -> HTMLResponse:
    """Show every sector ranked for each populated week in the latest months."""
    months = build_sector_summary()["months"]
    month_links = "".join(
        f"<a href='#weekly-month-{month['key']}'>{month['label']}</a>"
        for month in reversed(months)
    )
    month_sections = "".join(
        _render_weekly_month(month) for month in reversed(months)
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
.weekly-shell {{ width:100%; max-width:1700px; margin:auto;
  padding:30px clamp(18px,2.4vw,40px) 60px; }}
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
.weekly-month-heading h2 {{ margin:0; font-size:22px; letter-spacing:-.5px; }}
.weekly-month-heading span {{ color:var(--muted); font-size:12px; }}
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
.weekly-table {{ width:100%; min-width:680px; border-collapse:collapse; text-align:left; }}
.weekly-table th {{ padding:10px 16px; color:#758198; background:#f8f9fc;
  font-size:9px; font-weight:800; letter-spacing:.9px; text-transform:uppercase; }}
.weekly-table td {{ padding:10px 16px; border-top:1px solid #f0f2f6; }}
.weekly-rank-row:first-child {{ background:#f7f6ff; }}
.weekly-rank {{ width:72px; color:#8d96aa; font:750 11px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.weekly-sector a {{ color:#293750; font-size:13px; font-weight:700; text-decoration:none; }}
.weekly-sector a:hover {{ color:var(--accent); text-decoration:underline; }}
.weekly-rank-row:first-child .weekly-rank,.weekly-rank-row:first-child .weekly-sector a {{
  color:#5549cb; }}
.weekly-count {{ width:110px; color:#38465e; font-size:13px; font-weight:750; }}
.weekly-bar {{ width:100%; min-width:90px; height:7px; overflow:hidden;
  border-radius:99px; background:#edf0f7; }}
.weekly-bar span {{ display:block; height:100%; min-width:3px; border-radius:99px;
  background:linear-gradient(90deg,#7468f0,#a79eff); }}
.weekly-rank-row:first-child .weekly-bar span {{
  background:linear-gradient(90deg,#6255df,#9a8fff); }}
.weekly-share {{ width:80px; color:#7f899e; text-align:right; font-size:11px; }}
.weekly-empty {{ padding:18px; border:1px dashed #d9deea; border-radius:12px;
  color:var(--muted); background:white; }}
.weekly-footer {{ margin-top:22px; color:#818ba0; font-size:11px; }}
@media(max-width:600px) {{
  .weekly-shell {{ padding:19px 13px 38px; }}
  .weekly-hero {{ padding:24px 20px; }}
  .weekly-card-heading {{ align-items:flex-start; padding:14px; }}
  .weekly-month-heading h2 {{ font-size:19px; }}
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
{month_sections}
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
    industry_lookup = load_industry_lookup()
    weekly_sections = []
    for week in reversed(selected_sector["weekly_stocks"]):
        if not week["symbols"]:
            continue
        stock_rows = "".join(
            "<tr class='stock-row' data-symbol='"
            f"{html.escape(symbol, quote=True)}'>"
            f"<td class='symbol-code'>{_render_tradingview_link(symbol)}</td>"
            f"<td class='sector-cell'>{escaped_sector}</td>"
            f"<td class='industry-cell'>"
            f"{html.escape(industry_lookup.get(symbol, ''))}</td></tr>"
            for symbol in week["symbols"]
        )
        weekly_sections.append(
            "<section class='week-card'>"
            f"<header class='week-card-header'><strong>{week['label']}</strong>"
            f"<span>{html.escape(week['date_range'])} · "
            f"{week['stock_count']} stocks</span></header>"
            "<div class='table-wrap'><table class='week-stock-table'>"
            "<thead><tr><th scope='col'>Symbol</th><th scope='col'>Sector</th>"
            "<th scope='col'>Industry</th></tr></thead>"
            f"<tbody>{stock_rows}</tbody></table></div></section>"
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
  border:1px solid var(--line); border-radius:14px;
  background:white; box-shadow:0 4px 12px #25334b06; }}
.week-card[hidden] {{ display:none; }}
.week-card-header {{ display:flex; justify-content:space-between; align-items:center;
  gap:10px; margin-bottom:13px; }}
.week-card-header strong {{ color:#293750; font-size:15px; }}
.week-card-header span {{ color:var(--muted); font-size:12px; }}
.table-wrap {{ width:100%; overflow-x:auto; border:1px solid var(--line);
  border-radius:11px; }}
.week-stock-table {{ width:100%; min-width:600px; border-collapse:collapse; text-align:left; }}
.week-stock-table th {{ padding:12px 16px; color:#66728a; background:#f7f8fc;
  font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase; }}
.week-stock-table td {{ padding:11px 16px; border-top:1px solid #edf0f5;
  color:#44516a; font-size:13px; }}
.week-stock-table tbody tr:hover {{ background:#fafaff; }}
.week-stock-table .symbol-code {{ width:25%; color:#25334b;
  font:750 16px ui-monospace,SFMono-Regular,Menlo,monospace; }}
.week-stock-table .symbol-code a {{ color:inherit; text-decoration:none; }}
.week-stock-table .symbol-code a:hover {{ color:#5549cb; text-decoration:underline; }}
.week-stock-table .sector-cell {{ width:32%; color:#5c55b5; font-weight:650; }}
.week-stock-table .industry-cell {{ width:43%; }}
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
  .week-stock-table td {{ padding:10px 8px; font-size:11px; }}
  .week-stock-table .symbol-code {{ font-size:15px; }} }}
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
<footer class="detail-footer">This list is based on the stock selection data for this month and sector.</footer>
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
</script></body></html>"""
    )


if __name__ == "__main__":
    print(f"Starting sector dashboard at {APP_URL}")
    threading.Timer(1.0, lambda: webbrowser.open(APP_URL)).start()
    uvicorn.run(app, host=APP_HOST, port=APP_PORT)