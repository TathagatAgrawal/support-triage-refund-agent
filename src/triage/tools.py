"""Backend tools over the mock SQLite database (spec §11): read-only lookups plus mock writes."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from triage.state import CustomerInfo, OrderInfo, OrderItem, PolicyClause, ReturnPolicy

DEFAULT_REFUND_LOOKBACK_DAYS = 90


def _parse_date(value: str | None) -> date | None:
    """Parse an ISO date string from the DB, passing through NULL."""
    return date.fromisoformat(value) if value else None


def get_order(conn: sqlite3.Connection, order_id: str) -> OrderInfo | None:
    """Return the order with its line items, or None if no such order exists."""
    row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if row is None:
        return None
    items = conn.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY item_id", (order_id,)
    ).fetchall()
    refunded = conn.execute("SELECT amount FROM refunds WHERE order_id = ?", (order_id,)).fetchall()
    return OrderInfo(
        order_id=row["order_id"],
        customer_id=row["customer_id"],
        ordered_at=date.fromisoformat(row["ordered_at"]),
        delivered_at=_parse_date(row["delivered_at"]),
        status=row["status"],
        items=[
            OrderItem(
                item_id=item["item_id"],
                sku=item["sku"],
                name=item["name"],
                category=item["category"],
                price=Decimal(item["price"]),
            )
            for item in items
        ],
        refunded_total=sum((Decimal(r[0]) for r in refunded), Decimal("0")),
    )


def get_customer(
    conn: sqlite3.Connection,
    customer_id: str,
    *,
    as_of: date,
    lookback_days: int = DEFAULT_REFUND_LOOKBACK_DAYS,
) -> CustomerInfo | None:
    """Return the customer with their refund count since `lookback_days` before `as_of`."""
    row = conn.execute("SELECT * FROM customers WHERE customer_id = ?", (customer_id,)).fetchone()
    if row is None:
        return None
    since = (as_of - timedelta(days=lookback_days)).isoformat()
    refund_count = conn.execute(
        """
        SELECT COUNT(*) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE o.customer_id = ? AND date(r.created_at) >= ?
        """,
        (customer_id, since),
    ).fetchone()[0]
    return CustomerInfo(
        customer_id=row["customer_id"],
        name=row["name"],
        created_at=date.fromisoformat(row["created_at"]),
        high_risk=bool(row["high_risk"]),
        recent_refunds=refund_count,
        refund_lookback_days=lookback_days,
    )


def get_return_policy(
    conn: sqlite3.Connection, categories: str | Sequence[str] | None = None
) -> ReturnPolicy:
    """Return the general policy clauses plus those of each given category (None = every clause)."""
    if categories is None:
        wanted: list[str] = []
        rows = conn.execute("SELECT * FROM policy_clauses ORDER BY clause_id").fetchall()
    else:
        wanted = [categories] if isinstance(categories, str) else list(dict.fromkeys(categories))
        placeholders = ", ".join("?" for _ in wanted) or "NULL"
        rows = conn.execute(
            f"SELECT * FROM policy_clauses WHERE category IS NULL OR category IN ({placeholders}) "
            "ORDER BY clause_id",
            wanted,
        ).fetchall()
    return ReturnPolicy(
        categories=wanted,
        clauses=[
            PolicyClause(
                clause_id=row["clause_id"],
                category=row["category"],
                title=row["title"],
                text=row["text"],
                return_window_days=row["return_window_days"],
                returnable=bool(row["returnable"]),
            )
            for row in rows
        ],
    )


def offer_alternative(
    conn: sqlite3.Connection, *, ticket_id: str, order_id: str | None, offer_type: str
) -> str:
    """Record a replacement / store-credit offer (mock write); return its ID (one per ticket)."""
    offer_id = f"OF-{ticket_id}"
    conn.execute(
        """
        INSERT INTO offers (offer_id, ticket_id, order_id, offer_type, created_at)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT (ticket_id) DO NOTHING
        """,
        (offer_id, ticket_id, order_id, offer_type, datetime.now(UTC).isoformat()),
    )
    conn.commit()
    row = conn.execute("SELECT offer_id FROM offers WHERE ticket_id = ?", (ticket_id,)).fetchone()
    return row[0]
