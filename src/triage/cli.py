"""`triage` command-line interface (spec §13.1): submit tickets, answer pauses, inspect results.

Global options pick the database (`--db`, env TRIAGE_DB, default `triage.db`) and the LLM profile
(`--profile`, env TRIAGE_LLM_PROFILE). Only `submit`, `reply`, `approve`, and `reject` call LLMs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from triage.service import DEFAULT_DB_PATH, TicketError, TicketView, TriageService, decision_json
from triage.state import Action, CustomerPreferences, PreferredOutcome, ProblemType

app = typer.Typer(
    help="Support triage & refund guardrail agent.", no_args_is_help=True, add_completion=False
)
console = Console()

# Replaced in tests to inject a service built with scripted LLM clients.
ServiceFactory = Callable[[Path, str | None, bool], TriageService]


def _default_factory(db: Path, profile: str | None, need_llm: bool) -> TriageService:
    """Open the real service."""
    return TriageService.open(db, profile=profile, need_llm=need_llm)


service_factory: ServiceFactory = _default_factory
_options: dict[str, Any] = {}


@app.callback()
def main(
    db: Annotated[Path, typer.Option(envvar="TRIAGE_DB", help="SQLite database file.")] = (
        DEFAULT_DB_PATH
    ),
    profile: Annotated[
        str | None, typer.Option(envvar="TRIAGE_LLM_PROFILE", help="LLM profile (config/llm.yaml).")
    ] = None,
) -> None:
    """Support triage & refund guardrail agent."""
    _options.update(db=db, profile=profile)


def _service(need_llm: bool) -> TriageService:
    """Build the service for the current command."""
    return service_factory(_options["db"], _options["profile"], need_llm)


def _fail(message: str) -> None:
    """Print an error and exit with status 1."""
    console.print(f"[bold red]Error:[/] {message}")
    raise typer.Exit(code=1)


# --------------------------------------------------------------------------- rendering


def _render(view: TicketView) -> None:
    """Print a ticket's status, the key stage outputs, and what it is waiting for."""
    s = view.state
    console.print(
        f"[bold]{s.ticket_id}[/]  customer {s.customer_id}  status [cyan]{s.status.value}[/]"
    )
    if s.router_result:
        r = s.router_result
        signals = ", ".join(r.risk_signals) or "none"
        console.print(f"  intake: {r.intent.value}, order {r.order_id}, risk {signals}")
    if s.proposal:
        p = s.proposal
        amount = f" {p.proposed_amount}" if p.proposed_amount is not None else ""
        console.print(
            f"  proposal: {p.primary_action.value}{amount} (fallback {p.fallback_action.value}), "
            f"{p.eligibility.value}, {p.reason_code.value}, cites {', '.join(p.policy_citations)}"
        )
        console.print(f"  rationale: [dim]{p.rationale}[/]")
    if s.guardrail_decision:
        g = s.guardrail_decision
        console.print(f"  guardrail: {g.outcome.value} [{', '.join(g.triggered_rules)}]")
    if s.final_decision:
        d = s.final_decision
        extra = f" {d.refund_amount} ({d.refund_id})" if d.refund_id else ""
        extra += f" ({d.offer_id})" if d.offer_id else ""
        console.print(f"  [green]decision: {d.resolution.value}{extra}[/], {d.reason_code.value}")
    if view.pending:
        _render_pending(view.pending)


def _render_pending(pending: dict[str, Any]) -> None:
    """Explain what the paused ticket is waiting for and how to answer."""
    ticket = pending["ticket_id"]
    if pending["type"] == "order_id_request":
        why = {
            "missing": "no order ID was given",
            "not_found": f"order {pending['order_id_given']} was not found",
            "not_owned": f"order {pending['order_id_given']} is not on this customer's account",
        }[pending["reason"]]
        body = (
            f"Waiting for the customer: {why} "
            f"(request {pending['attempt']} of {pending['max_attempts']}).\n"
            f'Answer with: triage reply {ticket} "<customer reply>"'
        )
    else:
        body = (
            f"Waiting for a reviewer. Triggered: {', '.join(pending['triggered_rules'])}\n"
            f"Answer with: triage approve {ticket} [--amount X] | triage reject {ticket} "
            "[--override replacement|store_credit|explain_policy]"
        )
        if pending.get("error"):
            body += f"\n[red]Previous answer rejected: {pending['error']}[/]"
    console.print(Panel(body, title="paused", border_style="yellow"))


# --------------------------------------------------------------------------- commands


@app.command()
def submit(
    message: Annotated[
        str, typer.Argument(help="The customer's ticket text (optional with --order + --problem).")
    ] = "",
    customer: Annotated[str, typer.Option("--customer", "-c", help="Customer ID.")] = "C-001",
    on: Annotated[
        str | None, typer.Option("--date", help="Business date YYYY-MM-DD (default today).")
    ] = None,
    order: Annotated[
        str | None, typer.Option("--order", help="Order the ticket is about (like a UI pick).")
    ] = None,
    item: Annotated[
        list[str] | None, typer.Option("--item", help="Item ID of --order (repeatable).")
    ] = None,
    problem: Annotated[
        ProblemType | None, typer.Option("--problem", help="What's wrong (form choice).")
    ] = None,
    prefer: Annotated[
        PreferredOutcome | None, typer.Option("--prefer", help="Preferred outcome.")
    ] = None,
) -> None:
    """Submit a ticket and run it until it finishes or pauses."""
    try:
        submitted_on = date.fromisoformat(on) if on else None
    except ValueError:
        _fail(f"Invalid --date {on!r}; use YYYY-MM-DD")
    preferences = CustomerPreferences(
        item_ids=item or [], problem=problem, preferred_outcome=prefer
    )
    try:
        view = _service(need_llm=True).submit(
            customer, message, submitted_on=submitted_on, order_id=order, preferences=preferences
        )
        _render(view)
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def reply(
    ticket_id: Annotated[str, typer.Argument(help="Ticket waiting for the customer.")],
    text: Annotated[str, typer.Argument(help="The customer's reply.")],
) -> None:
    """Answer a ticket's order-ID request as the customer."""
    try:
        _render(_service(need_llm=True).reply(ticket_id, text))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def approve(
    ticket_id: Annotated[str, typer.Argument(help="Ticket waiting for approval.")],
    amount: Annotated[
        str | None, typer.Option("--amount", help="Edited refund amount (default: proposed).")
    ] = None,
    note: Annotated[str, typer.Option("--note", help="Reviewer note.")] = "",
    reviewer: Annotated[str, typer.Option("--reviewer", envvar="TRIAGE_REVIEWER")] = "reviewer",
) -> None:
    """Approve the proposal (optionally with an edited refund amount)."""
    try:
        edited = Decimal(amount) if amount is not None else None
    except InvalidOperation:
        _fail(f"Invalid --amount {amount!r}")
    try:
        _render(_service(need_llm=True).approve(ticket_id, reviewer, amount=edited, note=note))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def reject(
    ticket_id: Annotated[str, typer.Argument(help="Ticket waiting for approval.")],
    override: Annotated[
        Action | None, typer.Option("--override", help="Resolution instead of the fallback.")
    ] = None,
    note: Annotated[str, typer.Option("--note", help="Reviewer note.")] = "",
    reviewer: Annotated[str, typer.Option("--reviewer", envvar="TRIAGE_REVIEWER")] = "reviewer",
) -> None:
    """Reject the proposal; the proposed fallback (or --override) is applied instead."""
    try:
        _render(_service(need_llm=True).reject(ticket_id, reviewer, override=override, note=note))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def retry(
    ticket_id: Annotated[str, typer.Argument(help="Ticket that stopped on an error.")],
) -> None:
    """Re-run a ticket that stopped on an error, from its last checkpoint."""
    try:
        _render(_service(need_llm=True).retry(ticket_id))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def pending() -> None:
    """List tickets waiting for a customer reply or a reviewer decision."""
    views = _service(need_llm=False).pending()
    if not views:
        console.print("No paused tickets.")
        return
    table = Table("ticket", "customer", "waiting for", "details")
    for view in views:
        p = view.pending or {}
        if p.get("type") == "order_id_request":
            details = f"order ID ({p['reason']}, request {p['attempt']}/{p['max_attempts']})"
            waiting = "customer"
        else:
            proposal = p.get("proposal") or {}
            details = (
                f"{proposal.get('primary_action')} {proposal.get('proposed_amount') or ''} "
                f"[{', '.join(p.get('triggered_rules', []))}]"
            )
            waiting = "reviewer"
        table.add_row(view.ticket_id, view.state.customer_id, waiting, details)
    console.print(table)


@app.command()
def show(ticket_id: Annotated[str, typer.Argument(help="Ticket ID.")]) -> None:
    """Show a ticket's stage outputs and what it is waiting for."""
    try:
        _render(_service(need_llm=False).view(ticket_id))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def decision(ticket_id: Annotated[str, typer.Argument(help="Ticket ID.")]) -> None:
    """Print the ticket's FinalDecision as JSON."""
    try:
        typer.echo(decision_json(_service(need_llm=False).view(ticket_id)))
    except TicketError as exc:
        _fail(str(exc))


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Interface to bind.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port to listen on.")] = 8000,
    business_date: Annotated[
        str | None,
        typer.Option("--date", help="Business date YYYY-MM-DD (2026-12-01 matches the seed data)."),
    ] = None,
    reload: Annotated[
        bool, typer.Option(help="Auto-reload on code changes (development).")
    ] = False,
) -> None:
    """Run the HTTP API (docs at http://HOST:PORT/docs)."""
    import os

    import uvicorn

    os.environ["TRIAGE_DB"] = str(_options["db"])
    if _options["profile"]:
        os.environ["TRIAGE_LLM_PROFILE"] = _options["profile"]
    if business_date:
        try:
            date.fromisoformat(business_date)
        except ValueError:
            _fail(f"Invalid --date {business_date!r}; use YYYY-MM-DD")
        os.environ["TRIAGE_BUSINESS_DATE"] = business_date
    uvicorn.run("triage.api.app:create_app", factory=True, host=host, port=port, reload=reload)


# Fact snapshots copied into the order_policy event: large, and the same for every ticket on an
# order. `audit --brief` leaves them out.
_SNAPSHOT_KEYS = ("order", "customer", "policy")


@app.command(name="audit")
def audit_cmd(
    ticket_id: Annotated[str, typer.Argument(help="Ticket ID.")],
    brief: Annotated[
        bool, typer.Option("--brief", help="Leave out the order/customer/policy snapshots.")
    ] = False,
) -> None:
    """Print the ticket's node-by-node audit log, including LLM calls."""
    try:
        events = _service(need_llm=False).audit(ticket_id)
    except TicketError as exc:
        _fail(str(exc))
    for event in events:
        payload = dict(event.payload)
        if brief:
            for key in _SNAPSHOT_KEYS:
                if key in payload:
                    payload[key] = "<snapshot omitted>"
            if payload.get("tool_calls") == []:
                del payload["tool_calls"]
        calls = payload.pop("llm_calls", [])
        console.print(f"[bold]{event.at:%H:%M:%S}[/] [cyan]{event.node}[/]")
        console.print(
            json.dumps(payload, indent=2, default=str, ensure_ascii=False),
            highlight=False,
            soft_wrap=True,
        )
        for call in calls:
            console.print(
                f"  llm: {call['role']} {call['model']} in={call['input_tokens']} "
                f"out={call['output_tokens']} {call['latency_ms']}ms {call.get('error') or ''}"
            )
