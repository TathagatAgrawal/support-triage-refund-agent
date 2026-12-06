"""Run eval cases through the real workflow (spec §14.4).

Each case gets a fresh database (seed data, empty ledger, empty checkpoints) and runs through
`TriageService` exactly as the CLI would. When the ticket pauses:

- for an order-ID request, the scripted customer sends the case's next `customer_replies` entry
  (if none is left, the ticket stays paused, which is itself a scorable outcome);
- for an approval request, the scripted reviewer answers with the case's `review` (default:
  approve as proposed).

Errors are recorded per case and the suite continues, except `QuotaExhaustedError`, which stops
the suite: the remaining cases would fail too. With the response cache in `auto` mode, re-running
later only spends quota on the cases that did not finish.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from triage.evals.dataset import DEFAULT_REVIEW_DECISION, EvalCase
from triage.graph import APPROVAL_REQUEST, ORDER_ID_REQUEST
from triage.llm import QuotaExhaustedError
from triage.state import (
    FinalDecision,
    GuardrailDecision,
    PolicyProposal,
    RefundRecord,
    ReviewDecision,
    RouterResult,
    TicketStatus,
)

SCRIPTED_REVIEWER = "eval-reviewer"
MAX_PAUSES = 8  # safety bound on reply/approval rounds per case

if TYPE_CHECKING:
    from triage.service import TriageService

ServiceFactory = Callable[[Path], "TriageService"]


class CaseResult(BaseModel):
    """Everything the scorers need from one case run."""

    case_id: str
    category: str
    profile: str
    status: str | None = None
    error: str | None = None
    router_result: RouterResult | None = None
    proposal: PolicyProposal | None = None
    guardrail_decision: GuardrailDecision | None = None
    final_decision: FinalDecision | None = None
    refund_record: RefundRecord | None = None
    order_id_requests: int = 0
    replies_sent: int = 0
    reviewed: bool = False
    tool_calls: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    llm_latency_ms: float = 0.0
    wall_ms: float = 0.0
    first_attempt_valid: dict[str, bool] = Field(
        default_factory=dict, description="Per LLM stage: valid output on the first attempt"
    )


class SuiteResult(BaseModel):
    """All case results for one profile, and why the run stopped early (if it did)."""

    profile: str
    results: list[CaseResult]
    aborted_reason: str | None = None
    skipped_case_ids: list[str] = Field(default_factory=list)


def _first_attempt_valid(events) -> dict[str, bool]:
    """Return, per LLM stage, whether its first run produced valid output on the first attempt."""
    seen: dict[str, bool] = {}
    for event in events:
        if event.node in ("router", "order_policy") and event.node not in seen:
            payload = event.payload
            if "outcome" in payload and payload["outcome"] != "from_form":  # no LLM call
                seen[event.node] = payload["outcome"] == "valid" and payload.get("attempts") == 1
    return seen


def run_case(
    case: EvalCase, make_service: ServiceFactory, workdir: Path, profile: str
) -> CaseResult:
    """Run one case in its own database and collect its outcome."""
    from triage.service import TicketError

    db_path = workdir / f"{case.id}.db"
    db_path.unlink(missing_ok=True)
    result = CaseResult(case_id=case.id, category=case.category, profile=profile)
    started = time.perf_counter()
    service = make_service(db_path)
    replies = iter(case.customer_replies)
    try:
        view = service.submit(
            case.customer_id,
            case.message,
            submitted_on=case.submitted_on,
            ticket_id=case.id,
            order_id=case.order_id,
            preferences=case.preferences,
        )
        for _ in range(MAX_PAUSES):
            pending = view.pending
            if pending is None:
                break
            if pending["type"] == ORDER_ID_REQUEST:
                reply = next(replies, None)
                if reply is None:
                    break  # the customer never answers: the ticket stays paused
                view = service.reply(case.id, reply)
                result.replies_sent += 1
            elif pending["type"] == APPROVAL_REQUEST:
                review = case.review
                decision = review.decision if review else DEFAULT_REVIEW_DECISION
                result.reviewed = True
                if decision == ReviewDecision.APPROVE:
                    view = service.approve(
                        case.id,
                        SCRIPTED_REVIEWER,
                        amount=review.approved_amount if review else None,
                        note=review.note if review else "",
                    )
                else:
                    view = service.reject(
                        case.id,
                        SCRIPTED_REVIEWER,
                        override=review.override_action if review else None,
                        note=review.note if review else "",
                    )
    except QuotaExhaustedError:
        raise
    except TicketError as exc:
        result.error = f"TicketError: {exc}"
    except Exception as exc:  # record any failure (provider error, bug) and keep going
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        result.wall_ms = round((time.perf_counter() - started) * 1000, 1)

    try:
        state = service.view(case.id).state
    except Exception:
        return result
    result.status = state.status.value
    result.router_result = state.router_result
    result.proposal = state.proposal
    result.guardrail_decision = state.guardrail_decision
    result.final_decision = state.final_decision
    result.refund_record = state.refund_record
    result.order_id_requests = len(state.order_id_requests)
    result.tool_calls = len(state.tool_calls)
    result.llm_calls = len(state.llm_trace)
    result.input_tokens = sum(r.input_tokens for r in state.llm_trace)
    result.output_tokens = sum(r.output_tokens for r in state.llm_trace)
    result.llm_latency_ms = round(sum(r.latency_ms for r in state.llm_trace), 1)
    result.first_attempt_valid = _first_attempt_valid(service.audit(case.id))
    return result


def run_suite(
    cases: Iterable[EvalCase],
    make_service: ServiceFactory,
    *,
    profile: str,
    workdir: Path,
    on_result: Callable[[CaseResult], None] | None = None,
) -> SuiteResult:
    """Run every case for one profile; stop early (keeping partial results) if quota runs out."""
    workdir.mkdir(parents=True, exist_ok=True)
    cases = list(cases)
    results: list[CaseResult] = []
    for index, case in enumerate(cases):
        try:
            result = run_case(case, make_service, workdir, profile)
        except QuotaExhaustedError as exc:
            return SuiteResult(
                profile=profile,
                results=results,
                aborted_reason=f"quota exhausted at case {case.id}: {exc}",
                skipped_case_ids=[c.id for c in cases[index:]],
            )
        results.append(result)
        if on_result is not None:
            on_result(result)
    return SuiteResult(profile=profile, results=results)


def status_is_paused(result: CaseResult) -> bool:
    """Return True if the case ended while still waiting for someone."""
    return result.status in (
        TicketStatus.AWAITING_CUSTOMER.value,
        TicketStatus.AWAITING_APPROVAL.value,
    )
