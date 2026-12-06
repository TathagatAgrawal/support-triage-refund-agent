# support-triage-refund-agent

A multi-agent customer-support workflow that routes tickets, checks order and return eligibility against policy, and refunds small, low-risk, in-policy requests automatically while pausing everything else for a human reviewer. Built to demonstrate stateful handoffs, deterministic guardrails, pause/resume execution, exactly-once side effects, and measurable evaluation, with a provider-agnostic LLM layer.

See [PROJECT_SPEC.md](PROJECT_SPEC.md) for the design and [PROGRESS.md](PROGRESS.md) for the implementation status.

## How it works

1. **Intake Router** (LLM) classifies the ticket (intent, risk signals such as prompt injection, used only by code) and extracts the order ID. If the order ID is missing or not the customer's, the workflow **pauses and asks the customer**.
2. **Order & Policy Agent** (LLM) proposes a resolution (eligibility, action, amount, items, fallback, policy citations) from the order, customer, and policy facts. Facts are prefetched by code by default; an agentic mode lets the model look them up with native tool calling.
3. **Guardrails** (pure code) decide: auto-approve, needs human approval, or blocked. Return windows are recomputed in code per item; refunds up to a configurable limit auto-complete only for low-risk customers.
4. **Approval** pauses for a reviewer, who can approve (optionally editing the amount) or reject (optionally overriding the fallback). State is checkpointed in SQLite, so any process can resume it.
5. **Refunds** are written to a ledger exactly once (database-enforced idempotency), and every ticket ends in a structured `FinalDecision`.

## Setup

```bash
uv sync
cp .env.example .env          # then fill in GEMINI_API_KEY and/or GROQ_API_KEY
uv run pytest                 # unit tests: no network, no API keys needed
```

The LLM provider, models, rate limits, and profiles are in `config/llm.yaml` (pick one with `TRIAGE_LLM_PROFILE` or `--profile`; default `gemini-dev`). Guardrail thresholds are in `config/workflow.yaml`.

## CLI

```bash
uv run triage --db demo.db submit "My headphones arrived with a dead earcup, refund please" --date 2026-12-01
uv run triage --db demo.db reply TKT-0001 "It's ORD-1042"
uv run triage --db demo.db pending
uv run triage --db demo.db approve TKT-0001 --amount 75 --note "partial refund"
uv run triage --db demo.db show TKT-0001
uv run triage --db demo.db audit TKT-0001
```

`--date 2026-12-01` matches the seed data's reference date. Add `--profile groq` (before the command) to use Groq.

## HTTP API

```bash
uv run triage --db demo.db serve --date 2026-12-01     # http://127.0.0.1:8000/docs
```

Customer-portal routes (orders with item IDs and return-by dates, help-form tickets for a selected order with optional text, answering questions) and reviewer-console routes (approval queue, full ticket detail, review submission, audit). The API is designed to back a simple task-oriented UI (spec §13.3).

## Web UI

A customer portal and a reviewer console over the API (spec §13.3), in `ui/` (Vite + React + Meta's Astryx components). Run the API first, then:

```bash
cd ui
npm install
npm run dev          # http://localhost:5173 (proxies /api to http://127.0.0.1:8000)
```

Set `TRIAGE_API_URL` to proxy to a different API address. See [ui/README.md](ui/README.md).

## Evals

```bash
uv run triage-eval --dry-run              # plan and quota check, no LLM calls
uv run triage-eval -p groq --limit 5      # smoke run
uv run triage-eval -p gemini-dev -p groq  # comparison report in evals/reports/
```

See [evals/README.md](evals/README.md). Live LLM tests and evals spend free-tier quota and never run in CI (`uv run pytest -m live` to run the live tests).
