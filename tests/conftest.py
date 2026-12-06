"""Shared pytest fixtures: seeded in-memory database, business date, and ticket factory."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from datetime import date

import pytest

from triage.db import seeded_connection
from triage.state import TicketState

BUSINESS_DATE = date(2026, 12, 1)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Yield a fresh in-memory database loaded with the seed data."""
    connection = seeded_connection()
    yield connection
    connection.close()


@pytest.fixture
def make_ticket() -> Callable[..., TicketState]:
    """Return a factory that builds a `TicketState` dated on the reference business date."""

    def factory(
        message: str, customer_id: str = "C-001", ticket_id: str = "TKT-0001"
    ) -> TicketState:
        """Build a ticket for `customer_id` with the given message."""
        return TicketState(
            ticket_id=ticket_id,
            customer_id=customer_id,
            customer_message=message,
            submitted_on=BUSINESS_DATE,
        )

    return factory
