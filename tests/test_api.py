"""HTTP API tests: customer portal and reviewer console routes, with scripted LLM clients."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from triage.api.app import AppServices, create_app
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import Deps, build_graph
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import TriageService
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    RouterResult,
)

BUSINESS_DATE = date(2026, 12, 1)
HEADPHONES_REFUND = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    item_ids=["IT-1042-1"],
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    policy_citations=["RET-30D", "DEF-01"],
    rationale="Defective within window.",
)


def _route(order_id: str | None) -> RouterResult:
    """A refund-request router result."""
    return RouterResult(intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id=order_id)


@pytest.fixture
def make_client(tmp_path):
    """Return a factory for a TestClient whose service replays the given scripts."""

    def factory(router_script=(), policy_script=(), *, llm_available: bool = True) -> TestClient:
        """Build the app over a temp DB."""
        db = tmp_path / "api.db"
        router, policy = ScriptedLLMClient(router_script), ScriptedLLMClient(policy_script)

        def service() -> TriageService:
            """A service with the shared scripted clients."""
            deps = Deps(conn=seeded_connection(db), router_llm=router, policy_llm=policy)
            return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

        def unavailable() -> TriageService:
            """Simulate a missing API key."""
            raise RuntimeError("Missing API key: set GEMINI_API_KEY in .env")

        services = AppServices(read=service, write=service if llm_available else unavailable)
        app = create_app(services, business_date=BUSINESS_DATE, cors_origins=["http://ui.test"])
        return TestClient(app)

    return factory


# --------------------------------------------------------------------------- meta + customers


def test_health_meta_and_openapi(make_client):
    """Health, form metadata, and the OpenAPI schema (UI contract) are served."""
    client = make_client()
    assert client.get("/health").json() == {"status": "ok"}
    meta = client.get("/meta").json()
    assert meta["business_date"] == "2026-12-01"
    assert Decimal(meta["auto_refund_limit"]) == Decimal("50")
    assert meta["llm_available"] is True
    assert "store_credit" in meta["override_actions"] and "refund" not in meta["override_actions"]
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/customers/{customer_id}/orders", "/reviews/{ticket_id}", "/tickets"} <= set(paths)


def test_customers_and_privacy(make_client):
    """Customer views never expose internal risk data; unknown IDs are 404."""
    client = make_client()
    customers = client.get("/customers").json()
    assert {c["customer_id"] for c in customers} >= {"C-001", "C-003"}
    carol = client.get("/customers/C-003").json()
    assert carol == {"customer_id": "C-003", "name": "Carol Example", "member_since": "2026-11-01"}
    assert client.get("/customers/C-999").status_code == 404


def test_orders_show_item_ids_and_return_by_dates(make_client):
    """Customers see their orders, item IDs, and per-item return-by dates."""
    client = make_client()
    orders = {o["order_id"]: o for o in client.get("/customers/C-001/orders").json()}
    assert list(orders) == ["ORD-1043", "ORD-1042"]  # newest first
    headphones = orders["ORD-1042"]["items"][0]
    assert headphones["item_id"] == "IT-1042-1"
    assert headphones["return_by"] == "2026-12-20" and headphones["within_window"] is True

    mixed = client.get("/customers/C-007/orders/ORD-1100").json()
    by_name = {i["name"]: i for i in mixed["items"]}
    assert by_name["Bluetooth Speaker"]["within_window"] is False  # 30-day electronics window
    assert by_name["Wool Scarf"]["return_by"] == "2026-12-19"  # 60-day apparel window

    eve = {o["order_id"]: o for o in client.get("/customers/C-005/orders").json()}
    assert eve["ORD-1080"]["items"][0]["returnable"] is False  # gift card
    assert eve["ORD-1081"]["items"][0]["return_by"] is None  # not delivered yet


def test_orders_of_other_customers_are_not_visible(make_client):
    """Asking for someone else's order is a 404, as if it did not exist."""
    assert make_client().get("/customers/C-002/orders/ORD-1042").status_code == 404


# --------------------------------------------------------------------------- ticket flows


def test_selected_order_needs_no_typed_id(make_client):
    """A ticket created from an order page uses that order even if the text names none."""
    client = make_client([_route(None)], [HEADPHONES_REFUND])
    body = {"customer_id": "C-001", "message": "One earcup is dead.", "order_id": "ORD-1042"}
    response = client.post("/tickets", json=body)
    assert response.status_code == 201, response.text
    ticket = response.json()
    assert ticket["order_id"] == "ORD-1042"
    assert ticket["waiting_for"] == "reviewer" and ticket["question"] is None
    assert [e["kind"] for e in ticket["timeline"]] == ["received", "in_review"]


def test_selected_order_must_belong_to_customer(make_client):
    """Selecting another customer's order is rejected before any LLM call."""
    client = make_client()
    body = {"customer_id": "C-002", "message": "help", "order_id": "ORD-1042"}
    assert client.post("/tickets", json=body).status_code == 404


def test_order_id_question_and_reply(make_client):
    """Without an order, the customer is asked; replying continues the ticket."""
    client = make_client([_route(None)], [HEADPHONES_REFUND])
    ticket = client.post(
        "/tickets", json={"customer_id": "C-001", "message": "Refund please"}
    ).json()
    assert ticket["waiting_for"] == "customer"
    assert ticket["question"].startswith("Which order is this about?")
    assert [e["kind"] for e in ticket["timeline"]] == ["received", "order_id_requested"]

    ticket_id = ticket["ticket_id"]
    after = client.post(f"/tickets/{ticket_id}/reply", json={"reply": "It's ORD-1042"}).json()
    assert after["waiting_for"] == "reviewer"
    assert [e["kind"] for e in after["timeline"]][-2:] == ["customer_replied", "in_review"]
    assert client.post(f"/tickets/{ticket_id}/reply", json={"reply": "again"}).status_code == 409


def test_reviewer_flow_with_edited_amount(make_client):
    """Queue → detail → invalid amount (409) → approve partial refund → customer sees outcome."""
    client = make_client([_route("ORD-1042")], [HEADPHONES_REFUND])
    ticket_id = client.post(
        "/tickets", json={"customer_id": "C-001", "message": "Dead earcup on ORD-1042, refund."}
    ).json()["ticket_id"]

    assert [t["ticket_id"] for t in client.get("/reviews/pending").json()] == [ticket_id]
    detail = client.get(f"/tickets/{ticket_id}").json()
    assert detail["triggered_rules"] == ["G-THRESHOLD"]
    assert detail["customer"]["high_risk"] is False
    assert detail["proposal"]["rationale"] == "Defective within window."
    pending = detail["pending"]
    assert pending["type"] == "approval_request" and Decimal(pending["max_refund"]) == Decimal(
        "149.99"
    )

    too_much = {"decision": "approve", "reviewer": "alex", "approved_amount": "200"}
    assert client.post(f"/reviews/{ticket_id}", json=too_much).status_code == 409
    mixed = {"decision": "approve", "reviewer": "alex", "override_action": "store_credit"}
    assert client.post(f"/reviews/{ticket_id}", json=mixed).status_code == 409
    assert client.post(f"/reviews/{ticket_id}", json={"decision": "approve"}).status_code == 422

    ok = {"decision": "approve", "reviewer": "alex", "approved_amount": "75.00"}
    done = client.post(f"/reviews/{ticket_id}", json=ok).json()
    assert done["resolution"] == "refund" and Decimal(done["refund"]["amount"]) == Decimal("75")
    assert client.get("/reviews/pending").json() == []

    seen = client.get(f"/customers/C-001/tickets/{ticket_id}").json()
    assert seen["outcome"]["resolution"] == "refund"
    assert Decimal(seen["outcome"]["refund_amount"]) == Decimal("75")
    assert [e["kind"] for e in seen["timeline"]][-2:] == ["refunded", "resolved"]
    assert "rationale" not in str(seen) and "G-THRESHOLD" not in str(seen)


def test_customer_ticket_views_are_private(make_client):
    """A customer can list their tickets but can't open another customer's."""
    client = make_client([_route("ORD-1042")], [HEADPHONES_REFUND])
    ticket_id = client.post(
        "/tickets", json={"customer_id": "C-001", "message": "Refund ORD-1042"}
    ).json()["ticket_id"]
    assert [t["ticket_id"] for t in client.get("/customers/C-001/tickets").json()] == [ticket_id]
    assert client.get("/customers/C-002/tickets").json() == []
    assert client.get(f"/customers/C-002/tickets/{ticket_id}").status_code == 404


def test_audit_and_ticket_filters(make_client):
    """Audit log and status filters work for the reviewer console."""
    client = make_client([_route("ORD-1042")], [HEADPHONES_REFUND])
    ticket_id = client.post(
        "/tickets", json={"customer_id": "C-001", "message": "Refund ORD-1042"}
    ).json()["ticket_id"]
    nodes = [e["node"] for e in client.get(f"/tickets/{ticket_id}/audit").json()]
    assert nodes[:3] == ["router", "order_check", "order_policy"]
    waiting = client.get("/tickets", params={"status": "awaiting_approval"}).json()
    assert [t["ticket_id"] for t in waiting] == [ticket_id]
    assert client.get("/tickets", params={"status": "resolved"}).json() == []
    assert client.get("/tickets/TKT-9999").status_code == 404


# --------------------------------------------------------------------------- availability + CORS


def test_reads_work_without_llm_and_writes_return_503(make_client):
    """With no API key, browsing works and ticket processing reports 503."""
    client = make_client(llm_available=False)
    assert client.get("/customers/C-001/orders").status_code == 200
    assert client.get("/meta").json()["llm_available"] is False
    response = client.post("/tickets", json={"customer_id": "C-001", "message": "hi"})
    assert response.status_code == 503 and "GEMINI_API_KEY" in response.json()["detail"]


def test_cors_allows_configured_ui_origin(make_client):
    """A browser UI on the configured origin may call the API."""
    response = make_client().get("/health", headers={"Origin": "http://ui.test"})
    assert response.headers["access-control-allow-origin"] == "http://ui.test"
