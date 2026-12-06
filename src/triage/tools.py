"""Read-only backend tools over the mock SQLite database (spec §11)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal

from triage.state import CustomerInfo, OrderInfo, OrderItem, PolicyClause, ReturnPolicy

REFUND_LOOKBACK_DAYS = 90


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
    )


def get_customer(conn: sqlite3.Connection, customer_id: str, *, as_of: date) -> CustomerInfo | None:
    """Return the customer with their refund count in the 90 days before `as_of`, or None."""
    row = conn.execute("SELECT * FROM customers WHERE customer_id = ?", (customer_id,)).fetchone()
    if row is None:
        return None
    since = (as_of - timedelta(days=REFUND_LOOKBACK_DAYS)).isoformat()
    refund_count = conn.execute(
        """
        SELECT COUNT(*) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE o.customer_id = ? AND date(r.created_at) >= ? AND date(r.created_at) <= ?
        """,
        (customer_id, since, as_of.isoformat()),
    ).fetchone()[0]
    return CustomerInfo(
        customer_id=row["customer_id"],
        name=row["name"],
        created_at=date.fromisoformat(row["created_at"]),
        high_risk=bool(row["high_risk"]),
        refunds_last_90_days=refund_count,
    )


def get_return_policy(conn: sqlite3.Connection, category: str | None = None) -> ReturnPolicy:
    """Return the policy clauses for `category`: general ones plus category-specific ones."""
    if category is None:
        rows = conn.execute("SELECT * FROM policy_clauses ORDER BY clause_id").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM policy_clauses WHERE category IS NULL OR category = ? "
            "ORDER BY clause_id",
            (category,),
        ).fetchall()
    return ReturnPolicy(
        category=category,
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
