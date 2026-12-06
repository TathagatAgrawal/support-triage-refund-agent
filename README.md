# support-triage-refund-agent

A multi-agent customer-support workflow that routes tickets, checks order and return eligibility against policy, and refunds small, low-risk, in-policy requests automatically while pausing everything else for a human reviewer. Built to demonstrate stateful handoffs, deterministic guardrails, pause/resume execution, exactly-once side effects, and measurable evaluation, with a provider-agnostic LLM layer.

See [PROJECT_SPEC.md](PROJECT_SPEC.md) for the design and [PROGRESS.md](PROGRESS.md) for the implementation status.

## How it works

1. **Intake Router** (LLM) classifies the ticket (intent, risk signals such as prompt injection, used only by code) and extracts the order ID. If the order ID is missing or not the customer's, the workflow **pauses and asks the customer**.
2. **Order & Policy Agent** (LLM) proposes a resolution (eligibility, action, amount, items, fallback, policy citations) from the order and policy facts (customer risk data stays in code, for the guardrails). Facts are prefetched by code by default; an agentic mode lets the model look them up with native tool calling.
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

## Run the app

Start the backend and the frontend in two terminals.

**1. Backend (HTTP API)**, from the repo root:

```bash
uv run triage --db demo.db serve --date 2026-12-01
```

- Serves on http://127.0.0.1:8000; interactive API docs at http://127.0.0.1:8000/docs.
- `--date 2026-12-01` matches the seed data's reference date, so return windows come out as intended.
- To pick the LLM profile, add `--profile groq` (or another profile from `config/llm.yaml`) before `serve`.
- The database file is created and seeded on first use. Use a new file name (e.g. `--db fresh.db`) to start from clean seed data, including the latest policy clauses.

**2. Frontend (web UI)**, from `ui/`:

```bash
cd ui
npm install        # first time only
npm run dev
```

- Open http://localhost:5173.
- The dev server proxies `/api` to http://127.0.0.1:8000; set `TRIAGE_API_URL` to use a different API address.

Stop either server with Ctrl+C. Browsing makes no LLM calls; submitting a ticket, replying, and reviewing do.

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

Started with `triage serve` (see [Run the app](#run-the-app)). Customer-portal routes (orders with item IDs and return-by dates, help-form tickets for a selected order with optional text, answering questions) and reviewer-console routes (approval queue, full ticket detail, review submission, audit). The API is designed to back a simple task-oriented UI (spec §13.3).

## Web UI

A customer portal and a reviewer console over the API (spec §13.3), in `ui/` (Vite + React + Meta's Astryx components). See [Run the app](#run-the-app) to start it and [ui/README.md](ui/README.md) for the screens and code layout.

## Evals

```bash
uv run triage-eval --dry-run              # plan and quota check, no LLM calls
uv run triage-eval -p groq --limit 5      # smoke run
uv run triage-eval -p gemini-dev -p groq  # comparison report in evals/reports/
```

See [evals/README.md](evals/README.md). Live LLM tests and evals spend free-tier quota and never run in CI (`uv run pytest -m live` to run the live tests).
