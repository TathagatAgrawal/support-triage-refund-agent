"""Tests for the Intake Router: order-ID normalization and customer follow-up replies."""

from __future__ import annotations

import pytest

from triage.agents.router import build_messages, route
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.state import RouterResult


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("ORD-1042", "ORD-1042"),
        ("#ORD-1042", "ORD-1042"),
        ("ord 1042", "ORD-1042"),
        ("ORD1042", "ORD-1042"),
        ("  ", None),
        ("12345", "12345"),
    ],
)
def test_order_id_is_normalized(raw, normalized):
    """Loose order-ID formats are normalized; blanks become None; unknown formats are kept."""
    assert RouterResult(intent="other", priority="low", order_id=raw).order_id == normalized


def test_replies_are_included_in_order_as_untrusted_text():
    """Customer replies follow the ticket, numbered, inside their own tags."""
    messages = build_messages("I want a refund", ["It's ORD-1043", "sorry, ORD-1042"])
    user = messages[1].content
    assert user.index("<ticket>") < user.index('<reply n="1">') < user.index('<reply n="2">')
    assert "ORD-1043" in user and "ORD-1042" in user
    assert "untrusted" in messages[0].content


def test_route_picks_order_id_from_reply():
    """The router's (scripted) answer about a reply-provided order ID is returned normalized."""
    llm = ScriptedLLMClient(
        [{"intent": "refund_request", "priority": "normal", "order_id": "ord1043"}]
    )
    result = route(llm, "I want a refund", customer_replies=["it's ord1043"])
    assert result.order_id == "ORD-1043"
    assert "it's ord1043" in llm.calls[0].messages[1].content
