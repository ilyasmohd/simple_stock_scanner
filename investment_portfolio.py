"""Check NSE holdings, positions, and orders using Kite account data."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PortfolioSnapshot:
    held: set[str]
    pending: set[str]
    observed: set[str]
    orders: list[dict]


def _text(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Kite returned a missing or invalid {key}.")
    return value.strip().upper()


def _quantity(row: dict, key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Kite returned a missing or invalid {key}.")
    return value


def _rows(value: object, label: str) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"Kite returned invalid {label}.")
    return value


def read_snapshot(client) -> PortfolioSnapshot:
    """Fetch broker data and check NSE exposure; BSE exposure is not matched."""
    holdings = _rows(client.holdings(), "holdings")
    positions = client.positions()
    if not isinstance(positions, dict):
        raise ValueError("Kite returned invalid positions.")
    net_positions = _rows(positions.get("net"), "net positions")
    orders = _rows(client.orders(), "orders")
    held: set[str] = set()
    pending: set[str] = set()
    observed: set[str] = set()
    for row in holdings:
        exchange = _text(row, "exchange")
        if exchange not in {"NSE", "BSE"}:
            raise ValueError(f"Unsupported holding exchange {exchange}.")
        if exchange == "BSE":
            continue
        symbol = _text(row, "tradingsymbol")
        quantity = _quantity(row, "quantity")
        t1_quantity = _quantity(row, "t1_quantity")
        mtf = row.get("mtf")
        if mtf is not None and not isinstance(mtf, dict):
            raise ValueError("Kite returned invalid MTF holding data.")
        mtf_quantity = _quantity(mtf, "quantity") if mtf else 0
        if quantity > 0 or t1_quantity > 0 or mtf_quantity > 0:
            held.add(symbol)
            observed.add(symbol)

    for row in net_positions:
        exchange = _text(row, "exchange")
        if exchange != "NSE":
            continue
        product = _text(row, "product")
        symbol = _text(row, "tradingsymbol")
        quantity = _quantity(row, "quantity")
        if product in {"CNC", "MTF"} and quantity > 0:
            held.add(symbol)
            observed.add(symbol)

    for row in orders:
        exchange = _text(row, "exchange")
        if exchange != "NSE" or _text(row, "transaction_type") != "BUY":
            continue
        symbol = _text(row, "tradingsymbol")
        status = _text(row, "status")
        filled = _quantity(row, "filled_quantity")
        if filled < 0:
            raise ValueError("Kite returned a negative filled quantity.")
        if status == "COMPLETE" and filled == 0:
            raise ValueError("Kite returned a completed buy with no filled quantity.")
        active = status not in {"COMPLETE", "REJECTED", "CANCELLED"}
        if active:
            pending.add(symbol)
        if filled > 0:
            observed.add(symbol)
            held.add(symbol)
    return PortfolioSnapshot(held, pending, observed, orders)
