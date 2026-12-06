"""SQLite connection helpers: create the schema and load deterministic seed data."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path


def _read_sql(name: str) -> str:
    """Return the contents of a bundled SQL file from the `triage.data` package."""
    return resources.files("triage.data").joinpath(name).read_text(encoding="utf-8")


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a SQLite connection with row access by column name and foreign keys enabled."""
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after the first schema version: (table, column, definition).
_ADDED_COLUMNS = [("tickets", "created_at", "TEXT")]


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases (created before the column existed) are missing."""
    for table, column, definition in _ADDED_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(conn: sqlite3.Connection, *, seed: bool = True) -> sqlite3.Connection:
    """Create all tables and, if `seed` is true and the DB is empty, load the mock data."""
    conn.executescript(_read_sql("schema.sql"))
    _migrate(conn)
    if seed and conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
        conn.executescript(_read_sql("seed.sql"))
    conn.commit()
    return conn


def seeded_connection(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a connection and ensure the schema and seed data are present."""
    return init_db(connect(path))
