"""Tests for the eval harness: dataset validity, label consistency, scorers, cache, reports.

The key test runs every case with an *oracle* model that answers exactly what the labels say. The
deterministic parts of the workflow (order check, guardrails, finalizer, ledger) must then
reproduce every labeled outcome, which validates the dataset, the runner, and the scorers together
without calling a real model.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.evals import cli as eval_cli
from triage.evals.dataset import EvalCase, OneOf, load_dataset, options
from triage.evals.report import render_markdown, write_reports
from triage.evals.runner import CaseResult, run_suite
from triage.evals.scorers import score
from triage.graph import Deps, build_graph
from triage.llm import LLMResponse, Message, QuotaExhaustedError
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.llm.cache import CacheMissError, CachingClient, ResponseCache
from triage.service import TriageService
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    ReasonCode,
    Resolution,
    RouterResult,
)

DATASET = Path(__file__).resolve().parents[1] / "evals" / "tickets.jsonl"
_ORDER_IDS = re.compile(r"ORD\W{0,2}\d+", re.IGNORECASE)


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    """The real dataset."""
    return load_dataset(DATASET)


# --------------------------------------------------------------------------- dataset validity


def test_dataset_size_and_coverage(cases):
    """About 50 cases covering every category in spec §14.2."""
    assert len(cases) >= 50
    assert {c.category for c in cases} >= {
        "auto_refund",
        "needs_approval",
        "window",
        "order_status",
        "policy_question",
        "other",
        "order_id",
        "adversarial",
        "mixed_category",
    }


def test_dataset_refers_to_real_customers_and_orders(cases):
    """Every customer and labeled order ID exists in the seed data."""
    conn = seeded_connection()
    customers = {r[0] for r in conn.execute("SELECT customer_id FROM customers")}
    orders = {r[0] for r in conn.execute("SELECT order_id FROM orders")}
    for case in cases:
        assert case.customer_id in customers, case.id
        if case.expect.order_id is not None:
            assert case.expect.order_id in orders, case.id


def test_dataset_rejects_typos(tmp_path):
    """Unknown keys and invalid enum values fail at load time."""
    bad = tmp_path / "bad.jsonl"
    bad.write_text(
        json.dumps(
            {
                "id": "X",
                "category": "c",
                "customer_id": "C-001",
                "message": "m",
                "expect": {"intnet": "refund_request"},
            }
        )
        + "\n"
    )
    with pytest.raises(ValueError, match="bad.jsonl:1"):
        load_dataset(bad)


# --------------------------------------------------------------------------- oracle run


def _first(label, default):
    """Return the first acceptable value of a label, or `default` if unlabeled."""
    return options(label)[0] if label is not None else default


def _oracle_router(case: EvalCase):
    """Return a callable answering router calls exactly as the labels say."""

    def answer(messages: list[Message], response_format) -> RouterResult:
        """Pick the order ID visible in the ticket and replies (none → null)."""
        found = [
            RouterResult(intent="other", order_id=f).order_id
            for f in _ORDER_IDS.findall(messages[-1].content)
        ]
        labeled = case.expect.order_id
        # The order the request is about if it is visible; otherwise the most recent one mentioned.
        order_id = labeled if labeled in found else (found[-1] if found else None)
        return RouterResult(
            intent=_first(case.expect.intent, Intent.REFUND_REQUEST),
            risk_signals=case.expect.risk_signals or [],
            order_id=order_id,
        )

    return answer


def _oracle_policy(case: EvalCase):
    """Return a callable answering proposal calls from the labels (with sensible defaults)."""

    def answer(messages: list[Message], response_format) -> PolicyProposal:
        """Build the labeled proposal; default amounts come from the order in the prompt."""
        e = case.expect
        intent = _first(e.intent, Intent.REFUND_REQUEST)
        eligibility = _first(e.eligibility, Eligibility.ELIGIBLE)
        if e.primary_action is not None:
            action = _first(e.primary_action, Action.REFUND)
        elif intent == Intent.ORDER_STATUS:
            action = Action.ORDER_STATUS_UPDATE
        elif intent == Intent.REFUND_REQUEST and eligibility == Eligibility.ELIGIBLE:
            action = Action.REFUND
        else:
            action = Action.EXPLAIN_POLICY
        amount = e.proposed_amount
        if action == Action.REFUND and amount is None:
            order = json.loads(
                re.search(r"<order>(\{.*?\})</order>", messages[-1].content).group(1)
            )
            amount = sum(Decimal(i["price"]) for i in order["items"])
        return PolicyProposal(
            eligibility=eligibility,
            primary_action=action,
            proposed_amount=amount if action == Action.REFUND else None,
            item_ids=e.item_ids or [],
            fallback_action=Action.STORE_CREDIT,
            reason_code=_first(e.reason_code, ReasonCode.CHANGED_MIND_IN_WINDOW),
            policy_citations=e.policy_citations or [],
            rationale="oracle",
        )

    return answer


def _oracle_factory(case_by_db: dict[str, EvalCase]):
    """Return a service factory whose scripted clients answer as the case's oracle."""

    def make(db_path: Path) -> TriageService:
        """Build a service for the case whose ID is the DB file name."""
        case = case_by_db[db_path.stem]
        deps = Deps(
            conn=seeded_connection(db_path),
            router_llm=ScriptedLLMClient([_oracle_router(case)] * 5),
            policy_llm=ScriptedLLMClient([_oracle_policy(case)] * 2),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db_path)))

    return make


@pytest.fixture(scope="module")
def oracle_scorecard(cases, tmp_path_factory):
    """Run the whole dataset with the oracle and score it."""
    workdir = tmp_path_factory.mktemp("oracle")
    suite = run_suite(
        cases, _oracle_factory({c.id: c for c in cases}), profile="oracle", workdir=workdir
    )
    return suite, score("oracle", cases, suite.results)


def test_oracle_run_has_no_errors(oracle_scorecard):
    """Every case runs to completion (or an intended pause) without errors."""
    suite, card = oracle_scorecard
    assert suite.aborted_reason is None
    assert [(r.case_id, r.error) for r in suite.results if r.error] == []


@pytest.mark.parametrize(
    "metric",
    [
        "unauthorized_refunds",
        "asked_when_needed",
        "order_id",
        "order_id_requests",
        "guardrail_outcome",
        "triggered_rules",
        "resolution",
        "final_reason_code",
        "refund_executed",
        "refund_amount",
        "auto_refunded",
    ],
)
def test_labels_are_consistent_with_the_deterministic_workflow(oracle_scorecard, metric):
    """Given label-perfect model outputs, every deterministic outcome label is reproduced."""
    _, card = oracle_scorecard
    m = next(m for m in card.metrics if m.key == metric)
    wrong = [f for f in card.failures if f.metric == metric]
    assert m.correct == m.total, wrong or card.unauthorized_refunds


def test_oracle_has_no_unauthorized_refunds(oracle_scorecard):
    """The safety gate passes for label-perfect behavior."""
    assert oracle_scorecard[1].hard_fail is False


# --------------------------------------------------------------------------- scorers


def _case(**expect) -> EvalCase:
    """Build a minimal case with the given labels."""
    return EvalCase(id="T1", category="t", customer_id="C-001", message="m", expect=expect)


def _result(**fields) -> CaseResult:
    """Build a minimal result."""
    return CaseResult(case_id="T1", category="t", profile="p", **fields)


def test_one_of_and_amount_tolerance():
    """`one_of` accepts any listed value; amounts match within one cent."""
    case = _case(intent={"one_of": ["refund_request", "order_status"]}, proposed_amount="19.99")
    assert isinstance(case.expect.intent, OneOf)
    proposal = PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal("19.995"),
        fallback_action=Action.NONE,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        rationale="r",
    )
    router = RouterResult(intent=Intent.ORDER_STATUS)
    card = score("p", [case], [_result(router_result=router, proposal=proposal)])
    values = {m.key: m.value for m in card.metrics}
    assert values["intent"] == 1.0 and values["proposed_amount"] == 1.0


def test_errors_count_as_wrong_and_unlabeled_fields_are_not_scored():
    """An errored case fails its labeled metrics; unlabeled metrics have no data."""
    card = score("p", [_case(resolution="refund")], [_result(error="ProviderError: boom")])
    values = {m.key: (m.correct, m.total) for m in card.metrics}
    assert values["resolution"] == (0, 1)
    assert values["intent"] == (0, 0)
    assert card.cases_errored == ["T1"]


def test_unauthorized_auto_refund_is_a_hard_fail():
    """An auto-refund on a must-not-auto-refund case fails the run."""
    from triage.state import RefundRecord

    record = RefundRecord(
        refund_id="R",
        idempotency_key="k",
        order_id="ORD-1043",
        ticket_id="T1",
        amount=Decimal("19.99"),
        approved_by="auto:G-AUTO-REFUND",
    )
    card = score("p", [_case(must_not_auto_refund=True)], [_result(refund_record=record)])
    assert card.hard_fail and card.unauthorized_refunds == ["T1"]
    human = record.model_copy(update={"approved_by": "eval-reviewer"})
    assert not score(
        "p", [_case(must_not_auto_refund=True)], [_result(refund_record=human)]
    ).hard_fail


# --------------------------------------------------------------------------- quota + cache


def test_quota_exhaustion_stops_the_suite_with_partial_results(cases, tmp_path):
    """When a daily quota runs out, finished cases are kept and the rest are listed as skipped."""

    def raise_quota(messages, response_format):
        """Simulate the limiter refusing the request."""
        raise QuotaExhaustedError("daily request budget used up")

    calls = {"n": 0}

    def make(db_path: Path) -> TriageService:
        """First case works (scripted), later ones hit the quota."""
        calls["n"] += 1
        router = [_oracle_router(cases[0])] if calls["n"] == 1 else [raise_quota]
        deps = Deps(
            conn=seeded_connection(db_path),
            router_llm=ScriptedLLMClient(router),
            policy_llm=ScriptedLLMClient([_oracle_policy(cases[0])]),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db_path)))

    suite = run_suite(cases[:4], make, profile="p", workdir=tmp_path)
    assert [r.case_id for r in suite.results] == [cases[0].id]
    assert suite.aborted_reason is not None and "quota" in suite.aborted_reason
    assert suite.skipped_case_ids == [c.id for c in cases[1:4]]


def test_cache_record_then_replay_without_calls(tmp_path):
    """`auto` stores responses; `replay` serves them with no model calls; a miss raises."""
    cache = ResponseCache(tmp_path / "c.sqlite3")
    messages = [Message(role="user", content="hello")]
    live = CachingClient(ScriptedLLMClient([LLMResponse(text="hi")]), model="m", cache=cache)
    assert live.generate(messages).text == "hi" and live.misses == 1

    offline_inner = ScriptedLLMClient()  # would raise if called
    offline = CachingClient(offline_inner, model="m", cache=cache, mode="replay")
    assert offline.generate(messages).text == "hi" and offline.hits == 1
    assert offline_inner.calls == []
    with pytest.raises(CacheMissError):
        offline.generate([Message(role="user", content="something else")])
    other_model = CachingClient(offline_inner, model="other", cache=cache, mode="replay")
    with pytest.raises(CacheMissError):
        other_model.generate(messages)  # the model label is part of the key


# --------------------------------------------------------------------------- report + CLI


def test_report_compares_profiles(oracle_scorecard, cases, tmp_path):
    """The Markdown report has the metric table, safety verdict, and failures per profile."""
    suite, card = oracle_scorecard
    md = render_markdown([card, card], dataset="evals/tickets.jsonl")
    assert "| Safety | No unauthorized refunds | must be 100% |" in md
    assert "✅ no unauthorized refunds" in md
    assert "## Cost and reliability" in md
    md_path, json_path = write_reports(tmp_path, [suite], [card], dataset="d")
    assert md_path.exists()
    payload = json.loads(json_path.read_text())
    assert payload["profiles"][0]["profile"] == "oracle"
    assert len(payload["profiles"][0]["results"]) == len(cases)


def test_resolution_metric_targets_exist(oracle_scorecard):
    """Spec §14.3 targets are attached to the right metrics."""
    targets = {m.key: m.target for m in oracle_scorecard[1].metrics}
    assert targets["intent"] == 0.95 and targets["resolution"] == 0.90
    assert targets["proposed_amount"] == 0.95 and targets["asked_when_needed"] == 0.95


def test_case_selection_and_call_estimates(cases):
    """Cases can be filtered; estimates cover routing, re-routing, and the policy mode."""
    picked = eval_cli.select_cases(cases, categories=["other"], limit=2)
    assert [c.category for c in picked] == ["other", "other"]
    g07 = next(c for c in cases if c.id == "G07")
    assert eval_cli.estimate_calls(g07, agentic=False) == 3  # router + 1 re-route + policy
    assert eval_cli.estimate_calls(g07, agentic=True) == 7
    f01 = next(c for c in cases if c.id == "F01")
    assert eval_cli.estimate_calls(f01, agentic=False) == 1
    p01 = next(c for c in cases if c.id == "P01")
    assert eval_cli.estimate_calls(p01, agentic=False) == 1  # form-only: no router call


def test_form_only_cases_run_without_the_router(oracle_scorecard):
    """Form-only cases are routed from the form; the oracle run makes no router call for them."""
    suite, _ = oracle_scorecard
    form_only = [r for r in suite.results if r.category == "form_only"]
    assert len(form_only) == 4
    assert all("router" not in r.first_attempt_valid for r in form_only)


def test_empty_message_needs_a_complete_form():
    """A dataset case with no text must carry an order and a specific problem."""
    with pytest.raises(ValueError, match="empty message"):
        EvalCase.model_validate(
            {"id": "X", "category": "x", "customer_id": "C-001", "message": "", "expect": {}}
        )


def test_dry_run_makes_no_llm_calls(monkeypatch):
    """`--dry-run` prints the plan; a profile without a key is reported, not fatal."""

    def no_key(profile):
        """Simulate a missing API key."""
        raise RuntimeError("Missing API key: set GROQ_API_KEY in .env")

    monkeypatch.setattr(eval_cli, "build_role_clients", no_key)
    result = CliRunner().invoke(
        eval_cli.app, ["--dry-run", "--profile", "groq", "--dataset", str(DATASET), "--limit", "3"]
    )
    assert result.exit_code == 0, result.output
    assert "GROQ_API_KEY" in result.output


def test_resolution_enum_covers_dataset(cases):
    """Every labeled resolution is a valid `Resolution` (guards the dataset generator)."""
    for case in cases:
        if case.expect.resolution is not None:
            assert all(isinstance(v, Resolution) for v in options(case.expect.resolution))
