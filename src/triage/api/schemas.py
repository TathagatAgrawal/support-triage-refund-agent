"""API request and response schemas: the stable contract for a UI (spec §13.2, §13.3).

These are deliberately separate from the internal state models:

- **Customer-facing** shapes (`CustomerOut`, `OrderOut`, `CustomerTicketOut`) never expose internal
  signals: no risk flags, refund counts, guardrail rules, or model rationale.
- **Reviewer-facing** shapes (`TicketDetailOut`) carry everything a reviewer needs to decide.
- `PendingOut` describes what a paused ticket waits for, so a UI can render the right form.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from triage.state import (
    Action,
    Eligibility,
    GuardrailOutcome,
    Intent,
    Priority,
    ReasonCode,
    Resolution,
    ReviewDecision,
    RiskSignal,
    TicketStatus,
)

WaitingFor = Literal["customer", "reviewer"]


# --------------------------------------------------------------------------- shared


class MetaOut(BaseModel):
    """Enums and settings a UI needs to build forms and labels."""

    business_date: date = Field(description="Date used for return windows and new tickets")
    auto_refund_limit: Decimal
    max_order_id_requests: int
    actions: list[Action]
    override_actions: list[Action] = Field(description="Valid `override_action`s when rejecting")
    resolutions: list[Resolution]
    statuses: list[TicketStatus]
    llm_available: bool = Field(description="False if ticket processing is unavailable (no keys)")


class ErrorOut(BaseModel):
    """Error body for 404 / 409 / 503 responses."""

    detail: str


# --------------------------------------------------------------------------- customer-facing


class CustomerOut(BaseModel):
    """A customer as shown to themselves (no internal risk data)."""

    customer_id: str
    name: str
    member_since: date


class OrderItemOut(BaseModel):
    """An order line with what the customer can still do with it."""

    item_id: str
    sku: str
    name: str
    category: str
    price: Decimal
    returnable: bool
    return_window_days: int | None
    return_by: date | None = Field(description="Last day to return; null until delivered")
    within_window: bool


class OrderOut(BaseModel):
    """An order as shown in the customer portal."""

    order_id: str
    status: str
    ordered_at: date
    delivered_at: date | None
    total: Decimal
    refunded_total: Decimal
    items: list[OrderItemOut]


class TimelineEntry(BaseModel):
    """One customer-visible step in a ticket's history."""

    at: datetime
    kind: Literal[
        "received", "order_id_requested", "customer_replied", "in_review", "refunded", "resolved"
    ]
    text: str


class CustomerOutcome(BaseModel):
    """The result of a ticket in customer terms."""

    resolution: Resolution
    refund_amount: Decimal | None = None
    offer: Literal["replacement", "store_credit"] | None = None


class CustomerTicketOut(BaseModel):
    """A ticket as the customer sees it: progress, any question for them, and the outcome."""

    ticket_id: str
    order_id: str | None
    message: str
    status: TicketStatus
    waiting_for: WaitingFor | None
    question: str | None = Field(description="What the customer needs to answer, if anything")
    outcome: CustomerOutcome | None
    timeline: list[TimelineEntry]
    created_at: datetime | None


class TicketCreate(BaseModel):
    """A new ticket. Picking `order_id` in the UI means the customer need not type it."""

    customer_id: str
    message: str = Field(min_length=1, max_length=4000)
    order_id: str | None = Field(default=None, description="Order the customer selected")


class ReplyIn(BaseModel):
    """The customer's answer to an order-ID request."""

    reply: str = Field(min_length=1, max_length=2000)


# --------------------------------------------------------------------------- reviewer-facing


class ProposalOut(BaseModel):
    """The Order & Policy Agent's proposal."""

    eligibility: Eligibility
    primary_action: Action
    proposed_amount: Decimal | None
    item_ids: list[str]
    fallback_action: Action
    reason_code: ReasonCode
    policy_citations: list[str]
    rationale: str


class PendingOut(BaseModel):
    """What a paused ticket waits for; `type` tells a UI which form to render."""

    type: Literal["order_id_request", "approval_request"]
    # order_id_request
    reason: Literal["missing", "not_found", "not_owned"] | None = None
    attempt: int | None = None
    max_attempts: int | None = None
    order_id_given: str | None = None
    # approval_request
    proposal: ProposalOut | None = None
    triggered_rules: list[str] = Field(default_factory=list)
    max_refund: Decimal | None = Field(default=None, description="Upper bound for an edited amount")
    error: str | None = Field(default=None, description="Why the previous answer was rejected")


class ReviewIn(BaseModel):
    """A reviewer's decision on an approval request."""

    decision: ReviewDecision
    reviewer: str = Field(min_length=1)
    approved_amount: Decimal | None = Field(default=None, description="Only when approving")
    override_action: Action | None = Field(default=None, description="Only when rejecting")
    note: str = ""


class TicketOut(BaseModel):
    """A ticket in a list (reviewer queue, customer history)."""

    ticket_id: str
    customer_id: str
    order_id: str | None
    status: TicketStatus
    waiting_for: WaitingFor | None
    resolution: Resolution | None
    message: str
    created_at: datetime | None


class CustomerRiskOut(BaseModel):
    """Customer context a reviewer needs (never shown to the customer)."""

    customer_id: str
    name: str
    high_risk: bool
    recent_refunds: int
    refund_lookback_days: int


class RefundOut(BaseModel):
    """A ledger entry."""

    refund_id: str
    amount: Decimal
    approved_by: str


class TicketDetailOut(BaseModel):
    """Everything about a ticket, for reviewers and internal tools."""

    ticket_id: str
    customer_id: str
    message: str
    customer_replies: list[str]
    status: TicketStatus
    waiting_for: WaitingFor | None
    intent: Intent | None
    priority: Priority | None
    risk_signals: list[RiskSignal]
    order_id: str | None
    order: OrderOut | None
    customer: CustomerRiskOut | None
    proposal: ProposalOut | None
    guardrail_outcome: GuardrailOutcome | None
    triggered_rules: list[str]
    pending: PendingOut | None
    refund: RefundOut | None
    resolution: Resolution | None
    final_reason_code: ReasonCode | None
    offer_id: str | None
    llm_calls: int


class AuditEventOut(BaseModel):
    """One audit log entry."""

    id: int
    node: str
    at: datetime
    payload: dict
