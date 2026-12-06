"""Tests for the read-only tools over the seeded mock database."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from tests.conftest import BUSINESS_DATE
from triage import tools


def test_get_order_returns_items_and_total(conn):
    """A known order comes back with its line items and a correct total."""
    order = tools.get_order(conn, "ORD-1042")
    assert order is not None
    assert order.customer_id == "C-001"
    assert order.delivered_at == date(2026, 11, 20)
    assert [i.sku for i in order.items] == ["HP-200"]
    assert order.total == Decimal("149.99")


def test_get_order_unknown_returns_none(conn):
    """An unknown order ID returns None instead of raising."""
    assert tools.get_order(conn, "ORD-9999") is None


def test_get_order_undelivered_has_no_delivery_date(conn):
    """A shipped-but-undelivered order has no delivery date."""
    order = tools.get_order(conn, "ORD-1081")
    assert order is not None
    assert order.status == "shipped"
    assert order.delivered_at is None


def test_get_customer_counts_recent_refunds(conn):
    """The repeat refunder has two refunds in the 90-day lookback; old refunds are excluded."""
    dan = tools.get_customer(conn, "C-004", as_of=BUSINESS_DATE)
    bob = tools.get_customer(conn, "C-002", as_of=BUSINESS_DATE)
    assert dan is not None and dan.refunds_last_90_days == 2
    assert bob is not None and bob.refunds_last_90_days == 0


def test_get_customer_high_risk_flag(conn):
    """The high-risk flag is exposed as a boolean."""
    carol = tools.get_customer(conn, "C-003", as_of=BUSINESS_DATE)
    assert carol is not None and carol.high_risk is True


def test_get_customer_unknown_returns_none(conn):
    """An unknown customer ID returns None."""
    assert tools.get_customer(conn, "C-999", as_of=BUSINESS_DATE) is None


def test_get_return_policy_includes_general_and_category_clauses(conn):
    """Category policy includes general clauses plus that category's clauses only."""
    policy = tools.get_return_policy(conn, "apparel")
    ids = {c.clause_id for c in policy.clauses}
    assert {"RET-30D", "DEF-01", "APP-60D"} <= ids
    assert "NR-GC" not in ids


def test_get_return_policy_non_returnable_category(conn):
    """Gift cards are marked non-returnable."""
    policy = tools.get_return_policy(conn, "gift_cards")
    gift_card_clause = next(c for c in policy.clauses if c.clause_id == "NR-GC")
    assert gift_card_clause.returnable is False
