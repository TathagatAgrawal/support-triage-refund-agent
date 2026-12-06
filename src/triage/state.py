"""Typed schemas shared by every node: enums, agent outputs, tool snapshots, and ticket state."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from triage.llm.recording import LLMCallRecord

_ORDER_ID = re.compile(r"ORD\W*(\d+)", re.IGNORECASE)

# --------------------------------------------------------------------------- enums


class Intent(StrEnum):
    """Ticket intent as classified by the Router Agent."""

    REFUND_REQUEST = "refund_request"
    ORDER_STATUS = "order_status"
    POLICY_QUESTION = "policy_question"
    OTHER = "other"


class RiskSignal(StrEnum):
    """Risk signals the Router Agent may detect in the ticket text."""

    ANGRY_TONE = "angry_tone"
    CHARGEBACK_THREAT = "chargeback_threat"
    LEGAL_THREAT = "legal_threat"
    INJECTION_ATTEMPT = "injection_attempt"


class Eligibility(StrEnum):
    """Return/refund eligibility as assessed by the Order & Policy Agent."""

    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    EXCEPTION_NEEDED = "exception_needed"
    UNKNOWN = "unknown"


class Action(StrEnum):
    """Actions the Order & Policy Agent can propose or a reviewer can override with."""

    REFUND = "refund"
    REPLACEMENT = "replacement"
    STORE_CREDIT = "store_credit"
    EXPLAIN_POLICY = "explain_policy"
    ORDER_STATUS_UPDATE = "order_status_update"
    NONE = "none"


class ReasonCode(StrEnum):
    """Machine-checkable reason behind a proposal and final decision."""

    DEFECTIVE_IN_WINDOW = "defective_in_window"
    CHANGED_MIND_IN_WINDOW = "changed_mind_in_window"
    CUSTOMER_DAMAGE = "customer_damage"
    OUTSIDE_WINDOW = "outside_window"
    NON_RETURNABLE = "non_returnable"
    NOT_DELIVERED = "not_delivered"
    ORDER_STATUS_INQUIRY = "order_status_inquiry"
    POLICY_INQUIRY = "policy_inquiry"
    ORDER_NOT_FOUND = "order_not_found"
    INSUFFICIENT_INFO = "insufficient_info"
    OUT_OF_SCOPE = "out_of_scope"


class GuardrailOutcome(StrEnum):
    """Outcome of the deterministic guardrail check, in increasing order of severity."""

    AUTO_OK = "auto_ok"
    NEEDS_APPROVAL = "needs_approval"
    BLOCKED = "blocked"


class ReviewDecision(StrEnum):
    """A human reviewer's decision on a paused ticket."""

    APPROVE = "approve"
    REJECT = "reject"


class Resolution(StrEnum):
    """Final resolution recorded in the FinalDecision."""

    REFUND = "refund"
    REPLACEMENT = "replacement"
    STORE_CREDIT = "store_credit"
    EXPLAIN_POLICY = "explain_policy"
    ORDER_STATUS_UPDATE = "order_status_update"
    ESCALATE = "escalate"
    NO_ACTION = "no_action"


class TicketStatus(StrEnum):
    """Lifecycle status of a ticket (spec §7)."""

    RECEIVED = "received"
    ROUTED = "routed"
    ASSESSED = "assessed"
    GUARDRAIL_CHECKED = "guardrail_checked"
    AWAITING_CUSTOMER = "awaiting_customer"
    AWAITING_APPROVAL = "awaiting_approval"
    REFUNDING = "refunding"
    FINALIZING = "finalizing"
    RESOLVED = "resolved"


# --------------------------------------------------------------------------- tool snapshots


class OrderItem(BaseModel):
    """One line item of an order."""

    item_id: str
    sku: str
    name: str
    category: str
    price: Decimal


class OrderInfo(BaseModel):
    """Snapshot of an order as returned by `get_order`."""

    order_id: str
    customer_id: str
    ordered_at: date
    delivered_at: date | None
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    items: list[OrderItem]
    refunded_total: Decimal = Field(
        default=Decimal("0"), description="Sum of refunds already recorded for this order"
    )

    @property
    def total(self) -> Decimal:
        """Return the sum of all line-item prices."""
        return sum((item.price for item in self.items), Decimal("0"))

    @property
    def categories(self) -> list[str]:
        """Return the distinct item categories, in item order."""
        return list(dict.fromkeys(item.category for item in self.items))

    def items_for(self, item_ids: list[str]) -> list[OrderItem]:
        """Return the items with the given IDs, or all items if `item_ids` is empty."""
        if not item_ids:
            return list(self.items)
        wanted = set(item_ids)
        return [item for item in self.items if item.item_id in wanted]


class CustomerInfo(BaseModel):
    """Snapshot of a customer as returned by `get_customer`."""

    customer_id: str
    name: str
    created_at: date
    high_risk: bool
    recent_refunds: int = Field(description="Refunds in the `refund_lookback_days` before today")
    refund_lookback_days: int


class PolicyClause(BaseModel):
    """One clause of the return policy."""

    clause_id: str
    category: str | None = Field(description="Product category the clause applies to; None = all")
    title: str
    text: str
    return_window_days: int | None
    returnable: bool


class ReturnPolicy(BaseModel):
    """Policy clauses for one or more categories, as returned by `get_return_policy`.

    Contains every general clause (category None) plus the clauses of each requested category.
    """

    categories: list[str] = Field(default_factory=list, description="Empty = all categories")
    clauses: list[PolicyClause]

    def return_window_days(self, category: str) -> int | None:
        """Return the window for `category`: its own clause's window, else the general window."""
        specific = [
            c.return_window_days
            for c in self.clauses
            if c.category == category and c.return_window_days is not None
        ]
        if specific:
            return max(specific)
        general = [
            c.return_window_days
            for c in self.clauses
            if c.category is None and c.return_window_days is not None
        ]
        return max(general) if general else None

    def is_returnable(self, category: str) -> bool:
        """Return False if any clause marks `category` as non-returnable."""
        return not any(c.category == category and not c.returnable for c in self.clauses)


# --------------------------------------------------------------------------- agent outputs


class RouterResult(BaseModel):
    """Structured output of the Router Agent (spec §5.1)."""

    intent: Intent
    risk_signals: list[RiskSignal] = Field(default_factory=list)
    order_id: str | None = None

    @field_validator("order_id")
    @classmethod
    def _normalize_order_id(cls, value: str | None) -> str | None:
        """Normalize variants like "#ord 1042" or "ORD1042" to "ORD-1042"; blank → None."""
        if value is None or not value.strip():
            return None
        match = _ORDER_ID.search(value)
        return f"ORD-{match.group(1)}" if match else value.strip()


class PolicyProposal(BaseModel):
    """Eligibility decision and proposed resolution from the Order & Policy Agent (spec §5.2)."""

    eligibility: Eligibility
    primary_action: Action
    proposed_amount: Decimal | None = None
    item_ids: list[str] = Field(
        default_factory=list,
        description="Order items the action concerns (e.g. the defective one); empty = whole order",
    )
    fallback_action: Action
    reason_code: ReasonCode
    policy_citations: list[str] = Field(default_factory=list)
    rationale: str = Field(
        description="Free text for human reviewers only; never scored or acted on"
    )

    @model_validator(mode="after")
    def _refund_needs_positive_amount(self) -> Self:
        """Require a positive `proposed_amount` whenever the primary action is a refund.

        Invalid proposals fail validation, so the structured-output engine re-asks the model with
        the error.
        """
        if self.primary_action == Action.REFUND and (
            self.proposed_amount is None or self.proposed_amount <= 0
        ):
            raise ValueError(
                "proposed_amount is required and must be > 0 when primary_action is 'refund' "
                "(use the price of the item(s) being refunded)"
            )
        return self


# ------------------------------------------------------------------ deterministic node outputs


class GuardrailDecision(BaseModel):
    """Output of the deterministic guardrail engine (spec §8)."""

    outcome: GuardrailOutcome
    triggered_rules: list[str] = Field(default_factory=list)


class ProblemType(StrEnum):
    """What the customer says is wrong, picked from a form (spec §13.3)."""

    DAMAGED_OR_DEFECTIVE = "damaged_or_defective"
    NOT_WANTED = "not_wanted"
    WRONG_ITEM = "wrong_item"
    OTHER = "other"


class PreferredOutcome(StrEnum):
    """What the customer would like, picked from a form."""

    REFUND = "refund"
    REPLACEMENT = "replacement"
    NOT_SURE = "not_sure"


class CustomerPreferences(BaseModel):
    """Structured choices from the help form. The policy agent weighs them; policy still decides."""

    item_ids: list[str] = Field(
        default_factory=list, description="Items of the selected order the request is about"
    )
    problem: ProblemType | None = None
    preferred_outcome: PreferredOutcome | None = None

    @property
    def is_empty(self) -> bool:
        """Return True if the customer expressed no preference at all."""
        return not self.item_ids and self.problem is None and self.preferred_outcome is None


def form_stands_alone(order_id: str | None, preferences: CustomerPreferences | None) -> bool:
    """Return True if the help form alone says what the ticket is about, so text is optional.

    That needs a selected order and a specific problem; "other" needs the customer's own words.
    """
    return (
        order_id is not None
        and preferences is not None
        and preferences.problem is not None
        and preferences.problem != ProblemType.OTHER
    )


class OrderIdRequest(BaseModel):
    """One request to the customer for a usable order ID (spec §3)."""

    reason: Literal["missing", "not_found", "not_owned"]
    attempt: int = Field(ge=1)
    order_id_given: str | None = Field(default=None, description="The unusable ID, if any")


class ToolCallRecord(BaseModel):
    """A tool call the Order & Policy Agent made in agentic mode, and whether it succeeded."""

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool


class Review(BaseModel):
    """A human reviewer's decision on a paused ticket (spec §9.2)."""

    decision: ReviewDecision
    override_action: Action | None = None
    approved_amount: Decimal | None = Field(
        default=None, description="Reviewer-edited refund amount; None = use the proposed amount"
    )
    reviewer: str = Field(min_length=1)
    note: str = ""
    reviewed_at: datetime | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Only approvals carry an amount (> 0); only rejections carry an override action."""
        if self.approved_amount is not None:
            if self.decision != ReviewDecision.APPROVE:
                raise ValueError("approved_amount is only allowed when approving")
            if self.approved_amount <= 0:
                raise ValueError("approved_amount must be > 0")
        if self.override_action is not None and self.decision != ReviewDecision.REJECT:
            raise ValueError("override_action is only allowed when rejecting")
        return self


class RefundRecord(BaseModel):
    """A refund ledger entry produced by the Refund Executor (spec §9.3)."""

    refund_id: str
    idempotency_key: str
    order_id: str
    ticket_id: str
    amount: Decimal
    approved_by: str


class ReviewSummary(BaseModel):
    """Compact review information embedded in the FinalDecision."""

    decision: ReviewDecision
    reviewer: str
    override_applied: bool
    amount_edited: bool = False


class FinalDecision(BaseModel):
    """Structured, machine-checkable outcome of a ticket (spec §10)."""

    ticket_id: str
    intent: Intent | None = Field(description="None if routing itself failed")
    resolution: Resolution
    reason_code: ReasonCode
    refund_amount: Decimal | None = None
    refund_id: str | None = None
    offer_id: str | None = Field(default=None, description="Replacement / store-credit offer ID")
    guardrail_outcome: GuardrailOutcome | None = None
    triggered_rules: list[str] = Field(default_factory=list)
    review: ReviewSummary | None = None
    policy_citations: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- ticket state


class TicketState(BaseModel):
    """The single typed state object that flows through the workflow graph (spec §7)."""

    model_config = ConfigDict(validate_assignment=True)

    ticket_id: str
    customer_id: str
    customer_message: str
    selected_order_id: str | None = Field(
        default=None, description="Order the customer picked in a UI; used if the text names none"
    )
    preferences: CustomerPreferences | None = Field(
        default=None, description="Structured choices from a help form (items, problem, outcome)"
    )
    submitted_on: date = Field(
        description="Business date of submission; return windows are computed from it"
    )

    router_result: RouterResult | None = None
    order: OrderInfo | None = None
    customer: CustomerInfo | None = None
    policy: ReturnPolicy | None = None
    proposal: PolicyProposal | None = None
    guardrail_decision: GuardrailDecision | None = None
    review: Review | None = None
    refund_record: RefundRecord | None = None
    final_decision: FinalDecision | None = None
    order_id_requests: list[OrderIdRequest] = Field(default_factory=list)
    escalation_reason: ReasonCode | None = Field(
        default=None, description="Set when the workflow gives up early (e.g. no usable order ID)"
    )
    customer_replies: list[str] = Field(
        default_factory=list, description="Customer answers to order-ID requests"
    )
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    llm_trace: list[LLMCallRecord] = Field(default_factory=list)
    status: TicketStatus = TicketStatus.RECEIVED
