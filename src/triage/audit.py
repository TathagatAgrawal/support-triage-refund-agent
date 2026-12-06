"""Append-only audit log of node executions, stored in the `audit_events` table (spec §4.2, §12)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel


class AuditEvent(BaseModel):
    """One audit log entry: which node ran for which ticket, and what it produced."""

    id: int
    ticket_id: str
    node: str
    payload: dict[str, Any]
    at: datetime


def to_jsonable(value: Any) -> Any:
    """Convert Pydantic models, enums, decimals, and dates into plain JSON-compatible values."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list | tuple):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    return json.loads(json.dumps(value, default=str))


def record_event(
    conn: sqlite3.Connection, ticket_id: str, node: str, payload: dict[str, Any]
) -> None:
    """Append one event to the audit log."""
    conn.execute(
        "INSERT INTO audit_events (ticket_id, node, payload, at) VALUES (?, ?, ?, ?)",
        (ticket_id, node, json.dumps(to_jsonable(payload)), datetime.now(UTC).isoformat()),
    )
    conn.commit()


def events_for(conn: sqlite3.Connection, ticket_id: str) -> list[AuditEvent]:
    """Return a ticket's audit events in the order they were written."""
    rows = conn.execute(
        "SELECT id, ticket_id, node, payload, at FROM audit_events WHERE ticket_id = ? ORDER BY id",
        (ticket_id,),
    ).fetchall()
    return [
        AuditEvent(
            id=row[0],
            ticket_id=row[1],
            node=row[2],
            payload=json.loads(row[3]),
            at=datetime.fromisoformat(row[4]),
        )
        for row in rows
    ]
