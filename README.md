# support-triage-refund-agent

A multi-agent customer-support workflow that routes tickets, checks order and return eligibility against policy, and halts before issuing any refund until a human approves. Built to demonstrate stateful handoffs, deterministic guardrails, pause/resume execution, and measurable evaluation, with a provider-agnostic LLM layer.

See [PROJECT_SPEC.md](PROJECT_SPEC.md) for the full design.

## Setup

```bash
uv sync
uv run triage
uv run pytest
```
