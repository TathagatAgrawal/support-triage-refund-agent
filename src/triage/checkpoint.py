"""Durable checkpointing for pause/resume (spec §9.2).

Checkpoints store the full `TicketState` between runs, keyed by `thread_id` = `ticket_id`, so a
paused ticket can be resumed by a different process. LangGraph deserializes custom types only from
an allow-list (unregistered types will be blocked in future versions), so every model and enum the
state can contain is registered explicitly.
"""

from __future__ import annotations

import inspect
import sqlite3
from enum import Enum
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from triage import state as state_module
from triage.llm import recording


def allowed_state_types() -> list[tuple[str, str]]:
    """Return (module, name) for every Pydantic model and enum that can appear in a checkpoint."""
    allowed = []
    for module in (state_module, recording):
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and obj.__module__ == module.__name__
                and issubclass(obj, BaseModel | Enum)
            ):
                allowed.append((module.__name__, name))
    return sorted(allowed)


def make_serializer() -> JsonPlusSerializer:
    """Return a serializer that only deserializes our registered state types."""
    return JsonPlusSerializer(allowed_msgpack_modules=allowed_state_types())


def sqlite_checkpointer(path: str | Path) -> SqliteSaver:
    """Return a SQLite checkpointer at `path` (its own connection; tables are created on use)."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    return SqliteSaver(conn, serde=make_serializer())


def memory_checkpointer() -> InMemorySaver:
    """Return an in-memory checkpointer (tests and one-off runs)."""
    return InMemorySaver(serde=make_serializer())
