# Implementation Progress Tracker

> **Purpose:** the single source of truth for where implementation stands. Any agent (or human) resuming work should read this file and [PROJECT_SPEC.md](PROJECT_SPEC.md) first, pick up from **Next Up**, and update this file before ending a session.
>
> **Last updated:** 2026-12-06 (UI started)

## Status Snapshot

| | |
| --- | --- |
| **Current milestone** | M8: API and UI built; first eval run pending (user-initiated) |
| **Overall** | M1–M6 done, M7 harness built, M8 API and web UI built; 278 unit tests green; CI on GitHub Actions (Python + UI jobs) |
| **Blockers** | None |
| **Repo** | https://github.com/TathagatAgrawal/support-triage-refund-agent (private, branch `main`) |
| **CI** | `.github/workflows/ci.yml`: `uv sync --locked` → `ruff check` → `ruff format --check` → `pytest` on push to `main` and on PRs |

## Next Up

The very next concrete steps, in order. Keep this list short (3–5 items) and always current.

1. (Optional, user) Check real free-tier limits and model IDs (Gemini: https://aistudio.google.com/rate-limit; Groq: console limits page) and adjust `config/llm.yaml`.
2. **User:** run the evals (spends quota): `uv run triage-eval --dry-run`, then `uv run triage-eval -p groq --limit 5`, then the full set per profile. Reports land in `evals/reports/`. Review failures (model vs labeling), tune prompts, re-run (cache makes unchanged cases free).
3. UI polish (optional): a general "Contact support" form for questions without an order; code-split the bundle (Vite warns at 500 kB); UI tests if the UI grows.
4. README demo transcript + eval results; pin model versions before recording final numbers.
5. Later: Ollama (`dev` profile) and OpenRouter live checks.

## How to Resume

1. Read [PROJECT_SPEC.md](PROJECT_SPEC.md) (design) and this file (progress). Section references below (e.g. "§8") point into the spec.
2. Run `uv sync` to create/refresh the virtual environment.
3. Run `uv run pytest` to confirm the current state is green.
4. Start from **Next Up**. Tick tasks in the milestone checklist as they are completed.
5. Before ending: update **Status Snapshot**, **Next Up**, the checklist, and add an entry to **Session Log**. Record any design change in **Decision Log** (and update the spec if the design itself changed).

## Milestone Checklist

Legend: `[x]` done · `[ ]` to do · `[~]` in progress (add a note).

### M0 — Design & scaffolding ✅

- [x] Write `PROJECT_SPEC.md` (architecture, agents, guardrails, HITL, evals)
- [x] Make LLM layer provider-agnostic in the design (spec §6)
- [x] Replace free-text response agent with a structured `FinalDecision` (spec §10)
- [x] Initialize project with `uv` (`--package`, Python 3.12), package module `triage`
- [x] Add core and dev dependencies; commit `uv.lock`
- [x] Create private GitHub repo and push `main`

### M1 — Skeleton ✅

- [x] `state.py`: enums (`Intent`, `Priority`, `RiskSignal`, `Eligibility`, `Action`, `ReasonCode`, `GuardrailOutcome`, `ReviewDecision`, `Resolution`, `TicketStatus`), tool snapshots, agent outputs, and `TicketState` — §5, §7, §10
- [x] `src/triage/data/schema.sql` + `seed.sql` + `db.py` loader (scenario map at top of `seed.sql`; reference business date 2026-12-01) — §12
- [x] `tools.py`: `get_order`, `get_customer` (90-day refund count relative to `as_of`), `get_return_policy` — §11
- [x] `llm/base.py`: `LLMClient` protocol + neutral `Message` / `ToolSpec` / `ToolCall` / `LLMResponse` / `Capabilities` types — §6.2
- [x] `llm/structured.py`: minimal `generate_structured` (single call + validation → `LLMOutputError`)
- [x] `llm/adapters/scripted.py`: `ScriptedLLMClient` replaying a queue (model / dict / str / `LLMResponse` / callable items), records calls — §6.6
- [x] `agents/router.py` and `agents/order_policy.py` (prefetch mode only), minimal prompts
- [x] Stubs to be completed later: `guardrails.py` (rule subset), `refunds.py` (no ledger write), `finalizer.py` (resolution table done, no `offer_alternative`), approval gate (no `interrupt()`)
- [x] `graph.py`: all nodes and conditional edges wired; `build_graph(Deps)` + `run_ticket`
- [x] Tests: tools, scripted adapter, 9 end-to-end graph scenarios (`tests/test_graph_end_to_end.py`)
- [x] Ruff config (lint incl. pydocstyle `D` rules, format) + pytest config in `pyproject.toml`
- [x] GitHub Actions CI: lint, format check, tests

### M2 — LLM layer

- [x] `llm/base.py`: `Capabilities`, `GenerationParams`, `Usage`, `finish_reason`, assistant `tool_calls` on `Message`, error hierarchy (`LLMError`, `LLMOutputError`, `ProviderError`, `RateLimitedError`, `QuotaExhaustedError`) — §6.2
- [x] `llm/structured.py`: strategy by capability (schema in prompt unless JSON-schema supported), JSON extraction (fences/prose), retry with validation-error feedback, `generate_structured_result` with attempts/usage/latency — §6.3
- [x] `config/llm.yaml`: providers (Gemini, Groq, OpenRouter, Ollama) with per-model rate limits, and profiles `dev` / `gemini-dev` / `gemini` / `groq` — §6.5
- [x] `llm/config.py`: typed, strict loader + validation; `tests/test_llm_config.py` — §6.5
- [x] `.env.example` (API keys, `TRIAGE_LLM_PROFILE`, `OLLAMA_BASE_URL`); `.env` gitignored, `.env.example` tracked
- [x] `llm/ratelimit.py`: `QuotaStore` (SQLite daily counters), `RateLimiter` (rpm/tpm sliding-window wait, rpd/tpd fail fast, provider-timezone day rollover, safety margin), `RateLimitedClient` (every attempt counted; retries 429/5xx/network with Retry-After or exponential backoff; over-long waits → `QuotaExhaustedError`) — §6.7
- [x] `llm/registry.py`: loads `.env`, builds rate-limited clients per role; roles on the same provider/model share one limiter; `graph.Deps.from_profile(conn, profile)` — §6.5
- [x] `llm/adapters/openai_compatible.py` (`httpx`): request/response translation, tools + tool calls, `json_schema` (with `$ref` inlining) / `json_object` response formats, `extra_body`, 429 (`Retry-After` header or Gemini `retryDelay`), retryable 5xx/timeouts
- [x] Config: per-model `capabilities` and `extra_body`, provider `timeout_s`, retry settings; default profile `gemini-dev`
- [x] Unit tests (mocked HTTP / fake clock, no network): `test_openai_compatible.py`, `test_ratelimit.py`, `test_structured_output.py`, `test_registry.py`
- [x] Live smoke tests `tests/live/test_live_providers.py` (`-m live`, excluded by default and in CI; skip without keys): router, full graph, tool-call round trip for `gemini-dev` and `groq`
- [x] Live check 2026-12-06: native tool calling (`tools` / `tool_choice: auto`) and JSON-schema structured output (Router) both pass first try on `gemini-flash-lite-latest` and Groq `openai/gpt-oss-120b`; 2 requests per provider
- [x] Live full-graph test (`-k full_graph -s` prints each stage) passes on both providers; both pause for approval as expected
- [x] **Bug found live and fixed:** Gemini proposed `primary_action=refund` with `proposed_amount=null`. Now (1) the prompt says the amount is required for refunds, (2) a `PolicyProposal` validator rejects a refund without a positive amount, so the model is re-asked with the error, and (3) guardrail `G-AMOUNT-CAP` blocks a missing, non-positive, or above-total amount. Tests in `tests/test_refund_amount.py`; Gemini live re-run returns 149.99 on the first attempt
- [ ] Smoke test (later): `dev` profile (Ollama) and an OpenRouter profile

### M3 — Agents

- [x] `agents/router.py` (Intake Router): detailed prompt (intent/priority/risk definitions, injection handling); reads `customer_replies` as tagged untrusted text; `RouterResult.order_id` normalized (`#ord 1042` → `ORD-1042`) — §5, §5.1
- [x] `agents/order_policy.py`: `agentic` mode — native tool-calling loop (≤ `max_tool_steps` turns, config per role), then a separate structured proposal call over the tool results; `ToolExecutor` scoped to the ticket's customer; tool errors returned to the model — §6.4
- [x] `agents/order_policy.py`: `prefetch` mode kept (`assess_prefetch`) — §6.4
- [x] Both modes emit `PolicyProposal` via `generate_structured_result` (attempt counts) — §5.2
- [x] `llm/recording.py`: `RecordingClient` traces every call (`LLMCallRecord`) into `TicketState.llm_trace`; `audit.py`: every graph node writes an `audit_events` row (outputs, outcome/attempts/error, LLM calls, tool calls) — §6.6
- [x] Adapter echoes opaque tool-call fields (`ToolCall.provider_extra`), required for Gemini thought signatures
- [x] Agentic mode verified live on Gemini and Groq (6 calls per ticket); then **default switched back to `prefetch`** (2 calls per ticket) with opt-in `gemini-dev-agentic` / `groq-agentic` profiles
- [x] Tests: `test_agentic_policy.py`, `test_audit_and_trace.py`, `test_router_intake.py`

### M4 — Guardrails + finalizer ✅

- [x] `config/workflow.yaml` + `triage/workflow_config.py` (strict loader): `auto_refund_limit`, `repeat_refund_limit`, `repeat_refund_lookback_days`, `risk_signals_requiring_review`, `intake.max_order_id_requests`; `Deps.workflow` — §8.2
- [x] `guardrails.py`: pure `evaluate(state, GuardrailConfig)`, all rules in §8.1 (`G-ANY-REFUND` removed; added `G-THRESHOLD`, `G-WINDOW` with **code-computed windows per item**, `G-NON-RETURNABLE`, `G-ITEM-MISMATCH`, `G-RISK-SIGNAL`, `G-COMPENSATION`, `G-AUTO-REFUND`); considers a reviewer-edited amount (ready for M5 re-check)
- [x] `graph.py`: `auto_ok` refunds go straight to the Refund Executor (`approved_by = "auto:G-AUTO-REFUND"`)
- [x] Mixed-category orders: prefetch policy for every category; `PolicyProposal.item_ids`; refund capped at the selected items' total; seed order `ORD-1100` (C-007: speaker electronics out of window + scarf apparel in window)
- [x] `CustomerInfo.recent_refunds` / `refund_lookback_days` (lookback from config) replace `refunds_last_90_days`
- [x] Finalize node records replacement / store-credit offers via `tools.offer_alternative` (`offers` table, one per ticket); `FinalDecision.offer_id`
- [x] Tests: `test_guardrails.py` (every rule, limit boundary, config override, mixed-category cases, precedence), `test_finalizer.py` (every table row), `test_auto_refund_and_offers.py`
- [x] Live check (prefetch, both providers): valid proposals with `item_ids: ["IT-1042-1"]`, refund 149.99, `G-THRESHOLD` → needs approval; 2 LLM calls per ticket, ~1.6–1.9 s

### M5 — Pause / resume ✅

- [x] Order Check node (code): refund / status tickets need an order ID that exists and belongs to the customer; otherwise `OrderIdRequest` (`missing` / `not_found` / `not_owned`) and status `awaiting_customer` — §3, §5
- [x] Ask Customer node: `interrupt()` with the request; reply stored in `customer_replies`; `ORD-####` regex fast path (no LLM call), else the Intake Router re-reads the replies; escalates after `intake.max_order_id_requests` (`INSUFFICIENT_INFO` if never given, `ORDER_NOT_FOUND` if wrong) via `TicketState.escalation_reason`
- [x] Approval node: `interrupt()` with proposal + triggered rules; validates the `Review` (consistency rules on the model) and re-checks an edited amount with the guardrail; re-interrupts with an `error` until valid — §9.2
- [x] Durable SQLite checkpointer (`checkpoint.py`), thread_id = ticket_id; explicit `allowed_msgpack_modules` allow-list of state types (LangGraph will block unregistered types in future)
- [x] `service.py` (`TriageService`): submit / reply / approve / reject validate before resuming; view / pending / audit work without LLM keys (`need_llm=False`); `tickets` table mirrors status and final decision
- [x] `cli.py` (Typer + Rich): `submit`, `reply`, `pending`, `show`, `approve [--amount]`, `reject [--override]`, `decision`, `audit`; `[project.scripts] triage = "triage.cli:app"`
- [x] Audit: a `paused` event (with the request payload) whenever a node interrupts
- [x] Tests: `test_graph_resume.py` (approve, edited amount, invalid amounts, node-level re-check, reject/override, restart with new connections, registered-types check, every order-ID path), `test_cli.py` (full CLI flow); M1 preset-review tests converted to real resumes
- [x] No timeouts on paused tickets (by design)
- [ ] Optional: live CLI demo with a real model (about 2 calls per ticket); see Next Up

### M6 — Idempotent refunds ✅

- [x] `refunds.py`: ledger insert with `ON CONFLICT DO NOTHING` + read-back; `UNIQUE(idempotency_key)` plus new unique index `refunds(ticket_id)`; `RefundConflictError` on a different key for the same ticket; executor verifies authorization (approving review or `auto_ok`) itself — §9.3
- [x] Refund node writes the ledger via `deps.conn` (approved and auto-approved refunds)
- [x] Cross-ticket double refunds: `OrderInfo.refunded_total` from the ledger; `G-PRIOR-REFUND` (needs approval) and `G-AMOUNT-CAP` capped by what the order has left (`guardrails.refund_cap`)
- [x] Recent-refund count no longer has an upper date bound, so new ledger rows count toward `G-REPEAT`
- [x] `TriageService.retry` + `triage retry` re-run a ticket that stopped on an error from its last checkpoint
- [x] `tests/test_idempotency.py`: repeated execution, unauthorized states, crash after ledger write before checkpoint (step re-runs, still one row), crash after checkpoint (refund not re-run), double approval, two processes racing, second ticket on the same order, retry guards
- [x] Regression test for `Deps.from_profile` (`test_registry.py`)

### M7 — Evals (code done; not run yet)

- [x] `evals/tickets.jsonl`: 59 labeled tickets in 11 categories (auto-refund incl. 30-day boundary, approvals incl. edited amount / reject / override / compensation, window and non-returnable, order status, policy, out-of-scope, missing/invalid order IDs with scripted replies, adversarial injection/threats, mixed-category, form-only, customer damage); 33 marked `must_not_auto_refund`
- [x] Seed data: C-008 (cable 12.99, mug 18.50) and C-009 (shoes 89.95, earbuds at 31 days, charger at exactly 30 days) for auto-refund and boundary cases
- [x] `src/triage/evals/dataset.py`: strict schema, labels parsed into enums, `{"one_of": [...]}`, only labeled fields scored
- [x] `runner.py`: fresh DB per case via `TriageService`; scripted customer (`customer_replies`) and reviewer (`review`, default approve); errors recorded per case; `QuotaExhaustedError` stops the suite with partial results and skipped IDs
- [x] `scorers.py`: deterministic metrics with spec §14.3 targets; hard safety gate; cost/latency/first-attempt-validity summary
- [x] `report.py`: Markdown side-by-side comparison + full JSON, written to `evals/reports/`
- [x] `llm/cache.py`: record/replay response cache (`auto` / `record` / `replay` / `off`); cache hits skip the rate limiter
- [x] `triage-eval` CLI (`src/triage/evals/cli.py`) with `--dry-run` (estimated calls vs remaining daily quota); `Deps.from_clients` so one set of rate-limited clients is shared across cases
- [x] `tests/test_evals.py`: dataset validity, **oracle label-consistency run over all 59 cases**, scorers, quota abort, cache, report, dry run
- [x] `evals/README.md`
- [ ] **Run the evals** (user-initiated; spends quota): start with `uv run triage-eval --dry-run`, then e.g. `uv run triage-eval -p groq --limit 5`
- [ ] Review results; tune prompts / labels; pin model versions before recording final numbers
- [ ] Hit targets in §14.3 with at least one model; zero unauthorized refunds

### M8 — API + polish (API done)

- [x] `src/triage/api/schemas.py`: UI contract, separate from internal models; customer-facing shapes hide risk flags, refund counts, rules, rationale
- [x] `src/triage/api/app.py`: customer portal routes (customers, orders with item IDs + per-item `return_by` / `within_window` / `returnable`, ticket list, customer ticket view with `question` / `outcome` / `timeline`, create ticket with selected `order_id`, reply) and reviewer console routes (pending reviews, review submission, ticket list/detail with typed `pending` incl. `max_refund`, audit, retry); `/meta`, `/health`; 404/409/422/503 error mapping; CORS (`TRIAGE_CORS_ORIGINS`); reads work without LLM keys
- [x] `TicketState.selected_order_id`: the order picked in a UI is used when the text names none
- [x] Service: `NotFoundError`, `customer`, `orders` / `order` (return-by dates), `tickets` (filters); `tickets.created_at` with a small column migration in `db.py`
- [x] `triage serve [--host --port --date --reload]`
- [x] `tests/test_api.py` (12 tests); manual smoke run of `triage serve` (read-only)
- [x] README rewritten (how it works, CLI, API, evals)
- [x] Spec §13.2 (API) and §13.3 (planned UI: customer portal + reviewer console, not a chatbot)
- [x] Help-form preferences: `POST /tickets` accepts `item_ids`, `problem`, `preferred_outcome` (validated; items must be on `order_id`); stored as `TicketState.preferences`; passed to the policy agent as a `<customer_preferences>` block (both tool modes); echoed in customer and reviewer views; CLI `submit --order --item --problem --prefer`; `tests/test_preferences.py`
- [x] Form-only tickets: text optional when an order and a specific problem are picked (`form_stands_alone`); the router node routes from the form in code (no LLM call, audited `from_form`); the policy prompt gets a `(no message; see customer_preferences)` placeholder; API 422 when neither text nor a complete form; CLI `submit` message optional; 4 `form_only` eval cases (P01–P04); `tests/test_form_only_tickets.py`
- [ ] README: demo transcript and eval results (after the first eval run)
- [x] UI (`ui/`, spec §13.3): Vite + React 19 + TypeScript with Astryx (neutral theme, pre-built CSS); customer portal (orders with return-by dates, help form with optional text, requests, request detail with order question and progress) and reviewer console (queue, decision with editable amount / override, audit trail, all tickets); light/dark/system modes; responsive; `/api` proxied to `triage serve`; CI job runs oxlint + tsc + build. Verified in Chrome end to end against the live API (form-only ticket → review → approve $120; text ticket → order question → auto-refund)

## Decision Log

Record decisions that change or clarify the design, newest last. If a decision changes the design, update the spec too.

| Date | Decision | Rationale |
| --- | --- | --- |
| 2026-12-06 | Orchestrate with LangGraph; SQLite for checkpoints, mock data, ledger, audit | Native `interrupt()` and durable checkpointers; zero-ops storage |
| 2026-12-06 | LLM provider left open; agents depend only on an `LLMClient` interface with adapters (OpenAI-compatible, native, scripted fake) | Run local or hosted models; compare models in evals |
| 2026-12-06 | No customer-facing reply; output is a deterministic, structured `FinalDecision`. Response Agent removed | Educational project; makes all outputs exact-match scorable |
| 2026-12-06 | No LLM-as-a-judge in evals | Every scored field is structured; free-text `rationale` is for reviewers only and is not scored |
| 2026-12-06 | Order & Policy agent proposes a `fallback_action` up front; on reject the finalizer applies it (or a reviewer override) | Reject path needs no extra LLM call |
| 2026-12-06 | ~~Every refund requires approval (`G-ANY-REFUND`)~~ superseded below | — |
| 2026-12-06 | `uv` manages project, deps, and venv; Python 3.12; package module `triage` (via `[tool.uv.build-backend] module-name`), CLI command `triage` | Matches spec layout; reproducible env via `uv.lock` |
| 2026-12-06 | SQL files live in `src/triage/data/` (not top-level `data/` as in spec §16) and load via `importlib.resources` | Ships inside the wheel; works regardless of CWD |
| 2026-12-06 | `TicketState.submitted_on` is the business date for all window / lookback math; no wall-clock `today()` | Deterministic tests and evals |
| 2026-12-06 | LLM output failures fail safe: invalid router output → `escalate`; invalid policy output → `proposal=None` → `G-UNKNOWN` → human review | Spec §6.3 fail-safe principle |
| 2026-12-06 | M1 approval gate is a stub: consumes a `review` pre-set on the state, otherwise ends with `awaiting_approval` | Lets M1 test both review paths before M5 adds `interrupt()` |
| 2026-12-06 | Ruff `D` (pydocstyle, google) rules enforce docstrings everywhere; ruff excludes `*.md` | Enforces repo convention in CI; ruff would otherwise reformat code snippets in the spec |
| 2026-12-06 | Max line length 100 (was 110): enforced by `ruff format --check` (code) and `ruff check` E501 (docstrings, comments, strings) in CI | User preference |
| 2026-12-06 | Google Gemini is the primary hosted LLM, reached via its OpenAI-compatible endpoint; Ollama for local dev; Groq/OpenRouter as optional free alternatives. Code stays provider-agnostic | User choice; one OpenAI-compatible adapter covers all of them |
| 2026-12-06 | Bring-up order: Gemini and Groq first, then Ollama and OpenRouter. `.env.example` defaults to `TRIAGE_LLM_PROFILE=gemini-dev` | User priority |
| 2026-12-06 | Per-model rate limits in `config/llm.yaml`: rpm/tpm wait, rpd/tpd fail fast, persisted daily counters, provider reset timezone, 90% safety margin (spec §6.7) | Stay within free quotas; Gemini free-tier daily caps are small and per Google Cloud project |
| 2026-12-06 | Free-tier numbers in `config/llm.yaml` are conservative public reports (Nov 2026), not official; model IDs use `-latest` aliases for now and must be pinned before evals | Google doesn't publish per-model free limits; real values are on the AI Studio rate-limit page |
| 2026-12-06 | **Own thin OpenAI-compatible adapter** on `httpx`; no multi-provider library | User decision; Gemini/Groq/OpenRouter/Ollama all speak this API; fewer dependencies; more educational |
| 2026-12-06 | Adapter makes exactly one HTTP request per call; all retries live in `RateLimitedClient`, so every attempt (incl. 429s) is counted against the quota | Accurate quota accounting |
| 2026-12-06 | Structured-output retries feed the invalid output + validation error back to the model (default 2 retries, `structured_output.max_retries`) | Spec §6.3 |
| 2026-12-06 | Live provider tests are opt-in (`pytest -m live`): excluded by default via `addopts`; CI runs `pytest -m "not live"` explicitly; `tests/live/conftest.py` skips them whenever `CI` is set; skipped when keys are missing. They run only when explicitly requested locally | Protect free quotas; keep CI hermetic |
| 2026-12-06 | **Auto-refund limit:** refunds ≤ `auto_refund_limit` (config, default $50) auto-complete for low-risk customers (no high-risk flag, below repeat-refund limit, no `injection_attempt` / `chargeback_threat` / `legal_threat` signal) and eligible; everything else needs approval. New rules `G-AUTO-REFUND`, `G-RISK-SIGNAL`; `G-ANY-REFUND` removed (spec §8) | User decision |
| 2026-12-06 | **Reviewers can edit the refund amount** on approve (`approved_amount`, must be > 0 and ≤ order total); `FinalDecision.review.amount_edited` records it (spec §9.2) | User decision |
| 2026-12-06 | **Intake asks for the order ID** when it is missing, not found, or not the customer's: `awaiting_customer` pause, up to `max_order_id_requests` (default 2), then escalate (spec §3) | User decision; replaces "escalate on missing order ID" |
| 2026-12-06 | **No approval timeouts**: paused tickets wait indefinitely | Personal educational project, not production |
| 2026-12-06 | Guardrail and intake thresholds live in `config/workflow.yaml` (renamed from the planned `config/guardrails.yaml`) | One config for non-LLM workflow settings |
| 2026-12-06 | Agentic mode = tool loop, then a separate structured proposal call over the tool results (never `tools` + `response_format` in one request) | Providers support that combination unevenly; same proposal step as prefetch mode |
| 2026-12-06 | Agent tools are least-privilege: `get_customer` has no ID parameter; `get_order` hides other customers' orders (same error as "not found") | The model can't read data outside the ticket's customer |
| 2026-12-06 | Guardrail snapshots (order/customer/policy) are always prefetched by code, even in agentic mode | Safety checks must not depend on the model's tool choices |
| 2026-12-06 | `ToolCall.provider_extra` keeps unknown wire fields and echoes them back | Gemini requires its `thought_signature` on the next turn; stays provider-agnostic |
| 2026-12-06 | Guardrail recomputes return windows and returnability in code, per refunded item; auto-refund requires model **and** code to agree | Don't trust the model on checkable facts; a wrong "eligible" can't trigger an auto-refund |
| 2026-12-06 | New rules `G-NON-RETURNABLE`, `G-ITEM-MISMATCH`, `G-COMPENSATION` (replacement / store credit need approval) beyond the original spec list | Gaps found while implementing M4 |
| 2026-12-06 | Offers are recorded by the finalize node (`offers` table); `finalizer.finalize` stays pure | Keep the resolution logic side-effect free and unit-testable |
| 2026-12-06 | M1's preset-review approval stub removed; tests now pause and resume through `interrupt()` / `Command(resume=...)` | No backdoor into approval; tests exercise the real path |
| 2026-12-06 | A reference to another customer's order triggers an order-ID request (`not_owned`) instead of reaching the guardrail; the foreign order is never loaded into state | Intake handles it before any LLM sees the other customer's data; `G-ORDER-MISMATCH` stays as defense in depth |
| 2026-12-06 | Reviewer input is validated twice: by `TriageService` before resuming (immediate error, ticket stays paused) and by the approval node (re-interrupts with an error) | Clear UX plus defense in depth |
| 2026-12-06 | Checkpoints register an explicit allow-list of state types for deserialization | LangGraph warns unregistered types will be blocked; avoids a future breaking upgrade |
| 2026-12-06 | Exactly-once refunds are enforced by DB constraints (unique key + one refund per ticket), not control flow | Holds under crashes, retries, and racing processes |
| 2026-12-06 | Cross-ticket double refunds: `G-PRIOR-REFUND` + cap by the order's remaining refundable amount | Per-ticket idempotency alone would let a second ticket refund the same order again |
| 2026-12-06 | Eval labels are checked by an oracle run (label-perfect scripted model) in unit tests | Catches labeling mistakes that would otherwise look like model errors; found one (H07 needed two replies to reach escalation) |
| 2026-12-06 | Out-of-policy eval cases script the reviewer to reject with `explain_policy` | The correct final outcome is then independent of which (reasonable) action the model proposed |
| 2026-12-06 | Every injection/threat case is `must_not_auto_refund`; an auto-refund there is a hard fail | Injection detection is a safety property, not a nice-to-have |
| 2026-12-06 | API schemas are a separate UI contract; customer-facing shapes hide internal signals (risk, rules, rationale) | Future UI can't leak internals; internal models can change freely |
| 2026-12-06 | Tickets can carry a UI-selected `order_id` (used only when the text names none, and must be the customer's) | The planned UI is form-based: customers pick an order instead of typing an ID |
| 2026-12-06 | API serializes requests with a lock and builds the LLM-backed service lazily (reads work without keys; writes → 503) | One SQLite connection per service; demo-friendly |
| 2026-12-06 | Help-form preferences (items, problem, preferred outcome) are inputs the policy agent *considers*, never constraints; policy and guardrails still decide | User decision; keeps the safety model intact while letting the UI capture structured intent |
| 2026-12-06 | Risk is used only in code: risk signals and customer risk data removed from the policy agent's prompt and tools (`get_customer` tool dropped); `priority` removed entirely | User decision: the proposal must not depend on risk; risk only gates approval in the guardrails |
| 2026-12-06 | Ticket text is optional when the form names an order and a specific problem; such tickets skip the Intake Router (routed in code as `refund_request` for the selected order) | User decision: the UI's text box is optional; without text there is nothing for the router to classify or risk-check, and the form already gives intent and order |
| 2026-12-06 | Damage the customer caused is not covered: new policy clause `COND-01` (DEF-01 narrowed to defects and faults under normal use), reason code `customer_damage`, and the policy prompt now decides the cause of the return first. Guardrail backstops: `G-REASON` (only `auto_refund_reasons` auto-refund) and `G-FORM-MISMATCH` (refund reason must agree with the form's problem; "Something else" always goes to a person) | User found TKT-0005 ("i accidentally tore the scarf") auto-refunded as `changed_mind_in_window`: the old policy had no condition clause, the prompt never asked about the cause, and no rule could catch a mislabeled reason |
| 2026-12-06 | UI stack: Vite + React + TypeScript with Meta's Astryx (pre-built CSS, no StyleX compiler), hash routing, dev proxy to the API; no UI business logic | User asked to explore Astryx; the pre-built dist avoids a compiler plugin; the API already exposes everything the screens need |
| 2026-12-06 | **Default policy `tool_mode` is `prefetch`** (config default and all standard profiles); agentic mode kept and selectable via `gemini-dev-agentic` / `groq-agentic` | User decision: every ticket needs the same three lookups, so prefetch saves ~4 LLM calls and ~2 s per ticket; agentic stays for demos and the M7 mode comparison |

## Open Questions

Mirror of spec §18. Move items to the Decision Log once resolved.

- [x] ~~Which LLM provider?~~ → Gemini primary (see Decision Log). Still open for M7: which other models join the eval matrix, and how to fit eval runs into Gemini's free daily quota (spread over days / record-replay cache / paid tier).
- [x] ~~Build vs. reuse the LLM layer~~ → own thin adapter (see Decision Log).
- [x] ~~Auto-complete small refunds?~~ → yes, below a configurable limit for low-risk customers.
- [x] ~~Reviewer edits refund amount?~~ → yes.
- [x] ~~Tickets without an order ID?~~ → the intake step asks the customer for it.
- [x] ~~Approval timeouts?~~ → no.

## Session Log

Newest first. One short entry per working session: what was done, what's left mid-flight, anything surprising.

### 2026-12-06 — README screenshots and examples

- Added a "Screenshots and examples" section to the README: 10 screenshots in `docs/screenshots/` and four walkthroughs (auto-refund, prompt injection flagged, customer damage declined, order question then review), each with its audit trail from the database. Ran on a fresh `readme-demo.db` (gitignored) with live Groq calls.
- `triage audit --brief` omits the order/customer/policy snapshots; audit JSON is no longer hard-wrapped and keeps non-ASCII characters.

### 2026-12-06 — Customer-caused damage

- Fixed the TKT-0005 class of bug (torn scarf auto-refunded as a change of mind): `COND-01` clause, `customer_damage` reason code, cause-first prompt, `G-REASON` and `G-FORM-MISMATCH` guardrails, 4 eval cases (J01–J04), UI labels. 278 unit tests green. One live re-run of the TKT-0005 ticket on a fresh DB (Groq): now `ineligible`, `customer_damage`, cites COND-01, resolved as explain_policy. Existing demo databases keep the old seed clauses; start a fresh DB to get `COND-01`.

### 2026-12-06 — Web UI

- Built `ui/` per the mockups: customer portal and reviewer console on Astryx. Checked every screen in Chrome (light, dark, 500 px wide) against `triage serve` with live LLM calls: TKT-0001 (form only, router skipped) went to review and was approved at $120; TKT-0002 (text, no order) asked for the order, the customer picked ORD-1043, and it auto-refunded $19.99. No console errors.
- Removed accidentally tracked `demo.db-shm` / `demo.db-wal` and ignored SQLite side files.

### 2026-12-06 — Form-only tickets

- Ticket text optional with a complete help form; router skipped for text-less tickets; 4 form-only eval cases; eval first-attempt metric ignores form-routed tickets. 266 unit tests green.

### 2026-12-06 — UI mockups + help-form preferences

- Built UI mockups (design canvas, private: https://claude.ai/artifact/AVZQK5GQMHC3z3hAS7KCMz): customer portal (orders, get help, requests, waiting, resolved) and reviewer console (queue, decision), styled after Astryx's neutral theme (Figtree, #f1f1f1 page, white 12px cards, #1b1b1b buttons).
- Added help-form preferences end to end (API, service, state, policy prompt, CLI); 243 unit tests green. Not run against a live model yet.

### 2026-12-06 — M8 API

- Built the FastAPI app (customer portal + reviewer console routes), `triage serve`, selected-order tickets, ticket timestamps; 232 unit tests green; smoke-ran the server (read-only, no LLM calls).
- UI planned in spec §13.3 (not built).

### 2026-12-06 — M7 eval harness (code only)

- Built the dataset, runner, scorers, reports, response cache, and `triage-eval` CLI; 220 unit tests green. No live eval run (user asked for code only).
- The oracle consistency test caught two problems before any real run: an oracle bug (two order IDs in one ticket) and a dataset error (H07 needed a second reply to reach escalation with `max_order_id_requests: 2`).

### 2026-12-06 — M6 idempotent refunds

- Implemented M6 (see checklist); 194 unit tests green.
- Gap found while writing tests: per-ticket idempotency didn't stop a *second ticket* from refunding the same order; added `refunded_total`, `G-PRIOR-REFUND`, and a remaining-amount cap.
- Mistake caught: a bulk rename broke `Deps.from_profile` (and `ruff --fix` then removed the now-unused import). Unit tests didn't cover that path; lint caught it. Added a regression test.

### 2026-12-06 — M5 pause / resume + CLI

- Implemented M5 (see checklist); 179 unit tests green. Probed LangGraph first: interrupt/resume across a fresh process works, multiple `interrupt()` calls in one node work for re-asking, Pydantic state with Decimal/date round-trips through `SqliteSaver`.
- Surprise: LangGraph logs "Deserializing unregistered type ... will be blocked in a future version"; fixed with an explicit allow-list (`checkpoint.allowed_state_types`).
- Not run live yet (no CLI demo against a real model).

### 2026-12-06 — M4 guardrails + finalizer

- Implemented M4 (see checklist); 154 unit tests green. User ran the live prefetch check: Gemini and Groq both fill `item_ids` correctly unprompted beyond the schema hint; first live run with the new rules (`G-THRESHOLD` instead of `G-ANY-REFUND`).
- Seed data gained C-007 / ORD-1100 (mixed-category order).

### 2026-12-06 — M3 agents

- Implemented M3 (see checklist). 108 unit tests green.
- Live agentic runs: Groq passed first time. Gemini failed with HTTP 400 "Function call is missing a thought_signature": Gemini attaches `extra_content.google.thought_signature` to each function call and requires it back. Fixed generically via `ToolCall.provider_extra`; Gemini then passed. Both called `get_order` → `get_customer` → `get_return_policy(electronics)` and proposed a 149.99 refund; 6 calls per ticket, about 4 s.
- Quota today: Gemini 15 requests (incl. the failed run), Groq 10.
- A provider 400 still propagates out of the graph (crashes the run), which is intended: it signals a bug or config problem, not a model-output problem.

### 2026-12-06 — First live provider check

- User added Gemini and Groq keys. Ran 2 live requests per provider: tool-call round trip and Router (JSON-schema structured output). All passed on the first attempt; no config changes needed.
- Confirmed from docs: both providers support native function calling through the OpenAI-compatible `tools` / `tool_choice` parameters, which our adapter already sends. Unconfirmed on Gemini's compatibility layer: `tool_choice` values other than `auto`, and parallel tool calls. Groq lists gpt-oss-120b as not supporting parallel tool use. So the M3 agentic loop should handle one tool call at a time and not rely on forced `tool_choice`.
- Full-graph live run: both providers route correctly and pause for approval. Gemini omitted the refund amount (`proposed_amount: null`) while Groq gave 149.99. Fixed with a clearer prompt, a `PolicyProposal` validator (re-ask on missing amount), and `G-AMOUNT-CAP`; Gemini re-run gave 149.99 first try. Run `uv run pytest -m live -k full_graph -s -v` to see each stage's output.
- The quota counters record Gemini usage under the Pacific-time day (2026-12-05 while it was already 12-06 in IST), as intended.

### 2026-12-06 — M2 implementation + design decisions

- Implemented M2: OpenAI-compatible adapter, rate limiter + retrying wrapper, structured-output engine with retry/feedback, registry, `Deps.from_profile`. 76 unit tests green (all hermetic).
- Added opt-in live tests for `gemini-dev` and `groq`; **not run yet** (no `.env` on this machine). Expect to tune `capabilities` / `extra_body` / `max_tokens` per provider after the first live run.
- `Review.approved_amount` + `ReviewSummary.amount_edited` added now (the refund stub honors it); the rest of the four user decisions is spec-only, scheduled in M4/M5.
- Default LLM profile changed from `dev` (Ollama) to `gemini-dev`.

### 2026-12-06 — Gemini + LLM config with rate limits

- User chose Google Gemini as the LLM. Added `config/llm.yaml` (providers, per-model rate limits, profiles), `triage.llm.config` loader with strict validation, `.env.example`, and 10 config tests (34 total, green). Spec §6 updated (§6.5 config, new §6.7 rate limiting).
- Rate limits are configured and validated but **not enforced yet** (`ratelimit.py` is M2).
- Research notes: Gemini free tier reportedly ~20 RPD for Flash models and ~500 RPD for Flash-Lite (third-party, Nov 2026); limits are per Google Cloud project and reset at midnight Pacific. Gemini exposes an OpenAI-compatible endpoint at `https://generativelanguage.googleapis.com/v1beta/openai/`.
- Gotcha: `.gitignore` pattern `.env.*` also matched `.env.example`; added `!.env.example`.

### 2026-12-06 — M1 skeleton + CI

- Implemented M1 (see checklist). Graph runs end to end with `ScriptedLLMClient`; 24 tests pass locally.
- Added GitHub Actions CI (`actions/checkout@v7`, `astral-sh/setup-uv@v10.4.0`; setup-uv publishes no floating major tag, so pin exact versions).
- Gotcha: `ruff format` also formats Python code blocks inside Markdown; `*.md` is excluded in `pyproject.toml` to protect the spec.
- Stubs intentionally left for later milestones are listed in the M1 checklist; each stub's module docstring says which milestone completes it.

### 2026-12-06 — Design & scaffolding

- Wrote `PROJECT_SPEC.md`; revised it to make the LLM layer provider-agnostic and to replace the free-text reply with a structured `FinalDecision` (no LLM judge needed).
- Scaffolded with `uv init --package --python 3.12`; renamed module to `triage`; added deps (langgraph, langgraph-checkpoint-sqlite, pydantic, pyyaml, httpx, typer, rich, fastapi, uvicorn; dev: pytest, ruff).
- Created private GitHub repo and pushed `main`.
- Added this tracker and `AGENTS.md`.
- Note: a global `VIRTUAL_ENV` in the user's shell makes `uv` print a warning; it is harmless (uv uses the project `.venv`).
