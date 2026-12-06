"""`triage-eval`: run the labeled dataset against one or more LLM profiles and write a report.

Examples:
    uv run triage-eval --dry-run                          # plan + quota check, no LLM calls
    uv run triage-eval -p groq --limit 5                  # first 5 cases on Groq
    uv run triage-eval -p gemini-dev -p groq              # compare profiles
    uv run triage-eval -p groq --cache replay             # re-score from cached responses only

Live evals call real providers and spend free-tier quota; they never run in CI. Responses are
cached (`--cache auto` by default), so re-running after a quota stop only pays for unfinished cases.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.evals.dataset import DEFAULT_DATASET_PATH, EvalCase, load_dataset
from triage.evals.report import write_reports
from triage.evals.runner import CaseResult, SuiteResult, run_suite
from triage.evals.scorers import score
from triage.graph import Deps, build_graph
from triage.llm.cache import DEFAULT_CACHE_PATH, CacheMode, CachingClient, ResponseCache
from triage.llm.ratelimit import RateLimitedClient
from triage.llm.registry import RoleClients, build_role_clients
from triage.service import TriageService
from triage.state import Intent
from triage.workflow_config import load_workflow_config

DEFAULT_PROFILES = ["gemini-dev", "groq"]
DEFAULT_REPORT_DIR = Path("evals/reports")

app = typer.Typer(help="Run the eval dataset and write a report.", add_completion=False)
console = Console()


def select_cases(
    cases: list[EvalCase],
    *,
    ids: list[str] | None = None,
    categories: list[str] | None = None,
    limit: int | None = None,
) -> list[EvalCase]:
    """Filter cases by ID and category, then keep the first `limit`."""
    if ids:
        cases = [c for c in cases if c.id in set(ids)]
    if categories:
        cases = [c for c in cases if c.category in set(categories)]
    return cases[:limit] if limit else cases


def estimate_calls(case: EvalCase, agentic: bool) -> int:
    """Roughly estimate LLM calls for a case (no retries, no cache hits)."""
    calls = 1 if case.message.strip() else 0  # intake router (skipped for form-only tickets)
    calls += sum(1 for reply in case.customer_replies if "ord" not in reply.lower())  # re-route
    intent = case.expect.intent
    if intent is not None and getattr(intent, "value", None) == Intent.OTHER.value:
        return calls
    return calls + (5 if agentic else 1)  # policy: tool loop + proposal, or one proposal


def _service_factory(clients: RoleClients, cache: ResponseCache | None, mode: CacheMode):
    """Return a per-case service factory sharing one set of rate-limited (and cached) clients."""
    workflow = load_workflow_config()
    router, policy = clients.router, clients.policy
    if cache is not None and mode != "off":
        router = CachingClient(router, model=clients.router_model, cache=cache, mode=mode)
        policy = CachingClient(policy, model=clients.policy_model, cache=cache, mode=mode)

    def make(db_path: Path) -> TriageService:
        """Open a fresh service on `db_path` (new seed data, ledger, and checkpoints)."""
        deps = Deps.from_clients(
            seeded_connection(db_path), clients, workflow, router_llm=router, policy_llm=policy
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db_path)))

    return make


def _print_plan(profiles: list[str], cases: list[EvalCase]) -> None:
    """Print estimated LLM calls per profile next to the remaining daily quota."""
    table = Table("profile", "cases", "est. LLM calls (max)", "daily quota left", "note")
    for profile in profiles:
        try:
            clients = build_role_clients(profile)
        except (RuntimeError, KeyError) as exc:
            table.add_row(profile, str(len(cases)), "–", "–", f"[red]{exc}[/]")
            continue
        agentic = clients.policy_role.tool_mode == "agentic"
        estimate = sum(estimate_calls(c, agentic) for c in cases)
        left, note = "unlimited", ""
        limiters = {
            id(c.limiter): c.limiter
            for c in (clients.router, clients.policy)
            if isinstance(c, RateLimitedClient)
        }
        for limiter in limiters.values():
            if limiter.rpd is not None:
                used = limiter.usage_today()[0]
                left = f"{limiter.rpd - used} of {limiter.rpd} ({limiter.model})"
                if estimate > limiter.rpd - used:
                    note = "[yellow]may stop early; cached responses are reused on re-run[/]"
        table.add_row(profile, str(len(cases)), str(estimate), left, note)
    console.print(table)
    console.print("Estimates ignore cache hits (fewer calls) and retries (more calls).")


@app.command()
def main(
    profile: Annotated[
        list[str] | None, typer.Option("--profile", "-p", help="LLM profile(s) to evaluate.")
    ] = None,
    dataset: Annotated[Path, typer.Option(help="Dataset JSONL file.")] = DEFAULT_DATASET_PATH,
    case: Annotated[list[str] | None, typer.Option("--case", help="Only these case IDs.")] = None,
    category: Annotated[list[str] | None, typer.Option(help="Only these categories.")] = None,
    limit: Annotated[int | None, typer.Option(help="Only the first N selected cases.")] = None,
    cache_mode: Annotated[
        str, typer.Option("--cache", help="auto | record | replay | off")
    ] = "auto",
    cache_path: Annotated[Path, typer.Option(help="Response cache file.")] = DEFAULT_CACHE_PATH,
    out: Annotated[Path, typer.Option(help="Report directory.")] = DEFAULT_REPORT_DIR,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan and quota check only.")
    ] = False,
) -> None:
    """Run the eval dataset for each profile, score it, and write Markdown + JSON reports."""
    if cache_mode not in ("auto", "record", "replay", "off"):
        raise typer.BadParameter("--cache must be auto, record, replay, or off")
    profiles = profile or DEFAULT_PROFILES
    cases = select_cases(load_dataset(dataset), ids=case, categories=category, limit=limit)
    if not cases:
        console.print("[red]No cases selected.[/]")
        raise typer.Exit(code=1)
    _print_plan(profiles, cases)
    if dry_run:
        return

    cache = ResponseCache(cache_path) if cache_mode != "off" else None
    suites: list[SuiteResult] = []
    with tempfile.TemporaryDirectory(prefix="triage-eval-") as tmp:
        for name in profiles:
            console.rule(f"[bold]{name}")
            make = _service_factory(build_role_clients(name), cache, cache_mode)  # type: ignore[arg-type]

            def show(result: CaseResult) -> None:
                """Print one line per finished case."""
                state = "[red]error[/]" if result.error else (result.status or "?")
                console.print(f"  {result.case_id:<6} {result.category:<16} {state}")

            suite = run_suite(cases, make, profile=name, workdir=Path(tmp) / name, on_result=show)
            if suite.aborted_reason:
                console.print(f"[yellow]Stopped early: {suite.aborted_reason}[/]")
            suites.append(suite)

    scorecards = []
    for suite in suites:
        card = score(suite.profile, cases, suite.results)
        card.aborted_reason, card.skipped_case_ids = suite.aborted_reason, suite.skipped_case_ids
        scorecards.append(card)
    md_path, json_path = write_reports(out, suites, scorecards, dataset=str(dataset))
    console.print(f"Report: {md_path}\nResults: {json_path}")
    if any(card.hard_fail for card in scorecards):
        console.print("[bold red]HARD FAIL: unauthorized refunds (see report).[/]")
        raise typer.Exit(code=2)
