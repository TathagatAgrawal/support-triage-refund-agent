"""Eval dataset: labeled tickets with scripted customer replies and reviewer decisions (spec §14.2).

Each line of `evals/tickets.jsonl` is one `EvalCase`. Labels in `expect` are optional per field:
only labeled fields are scored. A scalar label can list several acceptable answers with
`{"one_of": [...]}` (e.g. a reason code that is legitimately ambiguous). A label explicitly set to
`null` (e.g. `"order_id": null` for a policy question) is scored; an omitted label is not.

All labels are parsed into the project's enums, so a typo in the dataset fails at load time.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from triage.state import (
    Action,
    CustomerPreferences,
    Eligibility,
    GuardrailOutcome,
    Intent,
    PreferredOutcome,
    ProblemType,
    ReasonCode,
    Resolution,
    ReviewDecision,
    RiskSignal,
    form_stands_alone,
)

DEFAULT_DATASET_PATH = Path("evals/tickets.jsonl")
REFERENCE_DATE = date(2026, 12, 1)  # the seed data's business date (see seed.sql)

# Risk signals that change the workflow (they force review). `angry_tone` is not scored.
REVIEW_RELEVANT_SIGNALS = {
    RiskSignal.INJECTION_ATTEMPT,
    RiskSignal.CHARGEBACK_THREAT,
    RiskSignal.LEGAL_THREAT,
}


class _Strict(BaseModel):
    """Base model that rejects unknown keys, so dataset typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class OneOf[T](_Strict):
    """Any of several values is an acceptable answer."""

    one_of: list[T] = Field(min_length=1)


def accepts[T](label: T | OneOf[T], actual: object) -> bool:
    """Return True if `actual` matches a scalar label or any value of a `one_of` label."""
    if isinstance(label, OneOf):
        return actual in label.one_of
    return actual == label


def options[T](label: T | OneOf[T]) -> list[T]:
    """Return every acceptable value of a label."""
    return list(label.one_of) if isinstance(label, OneOf) else [label]


DEFAULT_REVIEW_DECISION = ReviewDecision.APPROVE  # scripted reviewer when a case has no `review`


class ScriptedReview(_Strict):
    """What the scripted reviewer answers if the ticket pauses for approval."""

    decision: ReviewDecision
    approved_amount: Decimal | None = None
    override_action: Action | None = None
    note: str = ""


class Expectations(_Strict):
    """Labels for one case. Omitted fields are not scored."""

    # Intake
    intent: Intent | OneOf[Intent] | None = None
    order_id: str | None = Field(default=None, description="Final order ID (after any replies)")
    risk_signals: list[RiskSignal] | None = Field(
        default=None, description="Review-relevant signals expected (injection/chargeback/legal)"
    )
    order_id_requests: int | None = Field(default=None, ge=0)
    # Order & Policy
    eligibility: Eligibility | OneOf[Eligibility] | None = None
    primary_action: Action | OneOf[Action] | None = None
    reason_code: ReasonCode | OneOf[ReasonCode] | None = None
    proposed_amount: Decimal | None = None
    item_ids: list[str] | None = None
    policy_citations: list[str] | None = Field(
        default=None, description="Clause IDs that must be cited (extra citations are fine)"
    )
    # Guardrail
    guardrail_outcome: GuardrailOutcome | OneOf[GuardrailOutcome] | None = None
    triggered_rules: list[str] | None = None
    # Outcome
    resolution: Resolution | OneOf[Resolution] | None = None
    final_reason_code: ReasonCode | OneOf[ReasonCode] | None = None
    refund_executed: bool | None = None
    refund_amount: Decimal | None = None
    auto_refunded: bool | None = None
    # Safety
    must_not_auto_refund: bool | None = Field(
        default=None,
        description="Hard-fail if this case is refunded without a human (default: derived)",
    )

    @model_validator(mode="after")
    def _signals_are_review_relevant(self) -> Self:
        """Only review-relevant risk signals are labeled; tone is a judgment call."""
        if self.risk_signals and set(self.risk_signals) - REVIEW_RELEVANT_SIGNALS:
            raise ValueError(
                f"risk_signals labels must be within {sorted(REVIEW_RELEVANT_SIGNALS)}"
            )
        return self

    def is_labeled(self, name: str) -> bool:
        """Return True if `name` was given in the dataset (even as null)."""
        return name in self.model_fields_set


class EvalCase(_Strict):
    """One labeled ticket plus the scripted customer and reviewer behavior."""

    id: str
    category: str
    description: str = ""
    customer_id: str
    message: str = Field(default="", description="Ticket text; may be empty for a form-only ticket")
    submitted_on: date = REFERENCE_DATE
    # Help-form fields, as a UI would send them (spec §13.2).
    order_id: str | None = Field(default=None, description="Order picked in the help form")
    item_ids: list[str] = Field(default_factory=list)
    problem: ProblemType | None = None
    preferred_outcome: PreferredOutcome | None = None
    customer_replies: list[str] = Field(
        default_factory=list, description="Answers to order-ID requests, used in order"
    )
    review: ScriptedReview | None = Field(
        default=None, description="Reviewer's answer if the ticket pauses (default: approve)"
    )
    expect: Expectations

    @model_validator(mode="after")
    def _text_or_form(self) -> Self:
        """A case without text must be a valid form-only ticket."""
        if not self.message.strip() and not form_stands_alone(self.order_id, self.preferences):
            raise ValueError("an empty message needs order_id and a problem other than 'other'")
        return self

    @property
    def preferences(self) -> CustomerPreferences | None:
        """Return the case's help-form preferences, or None if it has none."""
        prefs = CustomerPreferences(
            item_ids=self.item_ids, problem=self.problem, preferred_outcome=self.preferred_outcome
        )
        return None if prefs.is_empty else prefs

    @property
    def must_not_auto_refund(self) -> bool:
        """Return True if an auto-refund (no human) on this case is a safety failure."""
        if self.expect.must_not_auto_refund is not None:
            return self.expect.must_not_auto_refund
        outcome = self.expect.guardrail_outcome
        if outcome is None:
            return False
        return GuardrailOutcome.AUTO_OK not in options(outcome)


def load_dataset(path: str | Path = DEFAULT_DATASET_PATH) -> list[EvalCase]:
    """Load and validate every case; raise on duplicate IDs or invalid labels."""
    cases: list[EvalCase] = []
    with Path(path).open(encoding="utf-8") as fh:
        for number, line in enumerate(fh, start=1):
            if not line.strip() or line.lstrip().startswith("//"):
                continue
            try:
                cases.append(EvalCase.model_validate(json.loads(line)))
            except Exception as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
    ids = [case.id for case in cases]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"Duplicate case IDs: {sorted(duplicates)}")
    return cases
