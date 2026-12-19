#!/usr/bin/env python3
"""
zerodha_buy.py

Place BUY orders for Indian equities via Zerodha Kite Connect API.

Mirrors zerodha_sell.py, but uses TRANSACTION_TYPE_BUY.
"""

import argparse
import logging
import re
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from kiteconnect import KiteConnect
from zerodha_session import (
    get_static_ip_proxies,
    get_todays_access_token,
    load_secrets,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
logger.propagate = False

NSE_TIMEZONE = ZoneInfo("Asia/Kolkata")


def normalize_nse_symbol(symbol: str) -> str:
    """Convert supported screener symbols to a Kite NSE trading symbol."""
    if not isinstance(symbol, str):
        raise ValueError("A trading symbol is required.")
    normalized = symbol.strip().upper()
    if normalized.startswith("NSE:"):
        normalized = normalized[4:]
    if normalized.endswith(".NS"):
        normalized = normalized[:-3]
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]*", normalized):
        raise ValueError(f"Invalid or unsupported NSE trading symbol: {symbol!r}")
    return normalized


def get_kite_client() -> KiteConnect:
    """Create an authenticated Kite client using the configured connection mode."""
    api_key, _ = load_secrets()
    access_token = get_todays_access_token()
    if not access_token:
        raise RuntimeError(
            "No valid Zerodha access token for today. Complete today's login "
            "through the sector dashboard, then try again."
        )
    kite_client = KiteConnect(api_key=api_key, proxies=get_static_ip_proxies())
    kite_client.reqsession.trust_env = False
    kite_client.set_access_token(access_token)
    return kite_client


def get_order_variety(kite_client: KiteConnect | None = None) -> str:
    """Select regular or AMO orders during Zerodha's normal NSE windows."""
    kite_client = kite_client or get_kite_client()
    now = datetime.now(NSE_TIMEZONE)
    current_time = now.time()
    if now.weekday() < 5 and time(9, 15) <= current_time < time(15, 30):
        logger.info("NSE time is %s; routing order as REGULAR.", now.isoformat())
        return kite_client.VARIETY_REGULAR
    if time(16, 0) <= current_time or current_time < time(8, 58):
        if time(1, 0) <= current_time < time(5, 30):
            raise ValueError("Zerodha AMOs are unavailable during 01:00-05:30 IST maintenance.")
        logger.info("NSE time is %s; routing order as AMO.", now.isoformat())
        return kite_client.VARIETY_AMO
    raise ValueError(
        "Outside normal NSE regular and Zerodha equity AMO windows. "
        "NSE equity AMOs begin at 16:00 IST."
    )


def place_equity_buy_order(
    symbol: str,
    qty: int,
    price: float | None = None,
    order_type: str = "MARKET",
    *,
    kite_client: KiteConnect | None = None,
) -> str:
    """
    Places a BUY order for Indian equities via Kite API.
    - Equity orders use NSE and CNC (delivery).
    - Market orders use Zerodha's automatic market protection.
    - Set order_type="LIMIT" and provide a price if you don't want a MARKET order.
    """
    symbol = normalize_nse_symbol(symbol)
    if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
        raise ValueError("The buy quantity must be a positive whole number.")
    if order_type not in {"MARKET", "LIMIT"}:
        raise ValueError("Order type must be MARKET or LIMIT.")
    if order_type == "LIMIT":
        try:
            limit_price = Decimal(str(price))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError("A positive limit price is required for a limit order.") from error
        if not limit_price.is_finite() or limit_price <= 0:
            raise ValueError("A positive limit price is required for a limit order.")
        price = float(limit_price)

    client = kite_client or get_kite_client()
    variety = get_order_variety(client)
    order_payload = {
        "variety": variety,
        "exchange": client.EXCHANGE_NSE,
        "tradingsymbol": symbol,
        "transaction_type": client.TRANSACTION_TYPE_BUY,
        "quantity": qty,
        "product": client.PRODUCT_CNC,
        "order_type": (
            client.ORDER_TYPE_MARKET if order_type == "MARKET" else client.ORDER_TYPE_LIMIT
        ),
        "price": price if order_type == "LIMIT" else 0,
        "validity": client.VALIDITY_DAY,
    }
    if order_type == "MARKET":
        order_payload["market_protection"] = -1
    logger.info("Submitting complete Zerodha buy order: %s", order_payload)
    try:
        order_id = client.place_order(**order_payload)
    except Exception:
        logger.exception("Zerodha buy order failed for %s", symbol)
        raise
    logger.info("Zerodha buy order accepted. Order ID: %s", order_id)
    return order_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Submit one Zerodha NSE CNC buy order.")
    parser.add_argument("symbol", help="NSE trading symbol")
    parser.add_argument("qty", type=int, help="Positive number of shares")
    parser.add_argument("--limit", type=float, help="Submit a limit order at this price instead of a market order.")
    args = parser.parse_args()
    order_id = place_equity_buy_order(
        args.symbol, args.qty, price=args.limit,
        order_type="LIMIT" if args.limit is not None else "MARKET",
    )
    print(f"Order accepted: {order_id}. Check Kite for execution status.")


if __name__ == "__main__":
    main()