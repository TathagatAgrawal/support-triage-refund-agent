# Implementation Progress Tracker

> **Purpose:** the single source of truth for where implementation stands. Any agent (or human) resuming work should read this file and [PROJECT_SPEC.md](PROJECT_SPEC.md) first, pick up from **Next Up**, and update this file before ending a session.
>
> **Last updated:** 2026-12-06

## Status Snapshot

| | |
| --- | --- |
| **Current milestone** | M2 — LLM layer (in progress) |
| **Overall** | M1 done; M2 started (LLM config + rate-limit settings for Gemini in place, not yet enforced); 34 tests green; CI on GitHub Actions |
| **Blockers** | None |
| **Repo** | https://github.com/TathagatAgrawal/support-triage-refund-agent (private, branch `main`) |
| **CI** | `.github/workflows/ci.yml`: `uv sync --locked` → `ruff check` → `ruff format --check` → `pytest` on push to `main` and on PRs |

## Next Up

The very next concrete steps, in order. Keep this list short (3–5 items) and always current.

1. **User:** decide "build vs. reuse the LLM layer" (recommendation: own thin OpenAI-compatible adapter on `httpx`; see Open Questions). Also: user creates `.env` from `.env.example` with `GEMINI_API_KEY` and `GROQ_API_KEY`, and verifies model IDs and free-tier limits (Gemini: https://aistudio.google.com/rate-limit; Groq: console limits page), updating `config/llm.yaml`.
   - **Priority (user, 2026-12-06): make Gemini and Groq work end to end first; Ollama and OpenRouter come after.**
2. Implement `src/triage/llm/adapters/openai_compatible.py` (must work against Gemini's OpenAI-compatible endpoint and Ollama), incl. tool-call translation, `429`/`Retry-After` handling.
3. Implement `src/triage/llm/ratelimit.py` per spec §6.7 (rpm/tpm wait, rpd/tpd fail fast, SQLite-persisted daily counters, provider reset timezone, safety margin) with tests using a fake clock.
4. Implement `src/triage/llm/registry.py`: load `.env` (add `python-dotenv` via `uv add`), load config (`triage.llm.config`), build rate-limited adapters for the active profile, and construct `graph.Deps`.
5. Strategy selection + retry-with-feedback in `src/triage/llm/structured.py` (spec §6.3) + `tests/test_structured_output.py`; then smoke-test with the `gemini-dev` and `groq` profiles (Ollama `dev` and OpenRouter later).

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

- [ ] `llm/base.py`: full `Capabilities`, `GenerationParams`, usage/latency in `LLMResponse` — §6.2
- [ ] `llm/structured.py`: strategy selection (JSON schema → JSON mode → prompt+extract), Pydantic validation, retry with error feedback, "invalid" result after max retries — §6.3
- [x] `config/llm.yaml`: providers (Gemini, Groq, OpenRouter, Ollama) with per-model rate limits, and profiles `dev` / `gemini-dev` / `gemini` / `groq` — §6.5
- [x] `llm/config.py`: typed, strict loader + validation; `tests/test_llm_config.py` — §6.5
- [x] `.env.example` (API keys, `TRIAGE_LLM_PROFILE`, `OLLAMA_BASE_URL`); `.env` gitignored, `.env.example` tracked
- [ ] `llm/ratelimit.py`: enforce `config/llm.yaml` limits — §6.7
- [ ] `llm/registry.py`: load `.env`, build rate-limited adapters per role from the active profile; API keys from env only — §6.5
- [ ] `llm/adapters/openai_compatible.py` (via `httpx`) incl. tool-call translation and `429` backoff
- [ ] `tests/test_structured_output.py` (valid, repairable, unrecoverable outputs)
- [ ] Smoke test (first): `gemini-dev` (Gemini free tier) and `groq` profiles, opt-in tests marked so CI never calls real models
- [ ] Smoke test (later): `dev` profile (Ollama) and an OpenRouter profile

### M3 — Agents

- [ ] `agents/router.py`: prompt + `RouterResult` output; flags `INJECTION_ATTEMPT` — §5.1
- [ ] `agents/order_policy.py`: `agentic` mode (bounded tool loop, max steps from config) — §6.4
- [ ] `agents/order_policy.py`: `prefetch` mode (orchestrator fetches data, model only reasons) — §6.4
- [ ] Both modes emit `PolicyProposal` incl. `fallback_action` and `reason_code` — §5.2
- [ ] Log every LLM call to the audit log (role, model, prompt hash, tokens, latency, retries, validation outcome) — §6.6

### M4 — Guardrails + finalizer

- [ ] `config/guardrails.yaml` (threshold, repeat-refund window/count, etc.) — §8.2
- [ ] `guardrails.py`: pure `evaluate(state) -> GuardrailDecision`, all rules in §8.1, precedence `blocked > needs_approval > auto_ok`, record all triggered rule IDs
- [ ] `tests/test_guardrails.py`: one test per rule + precedence + invalid-LLM-output → `G-UNKNOWN`
- [ ] `finalizer.py`: resolution logic table in §10; calls `offer_alternative` where relevant
- [ ] `tests/test_finalizer.py`: every row of the resolution table

### M5 — Pause / resume

- [ ] Approval node using LangGraph `interrupt()` — §9.2
- [ ] SQLite checkpointer keyed by `ticket_id`
- [ ] Resume payload validation (`decision`, `override_action`, `reviewer`, `note`)
- [ ] `cli.py` (Typer + Rich): `submit`, `pending`, `show`, `approve`, `reject --override`, `decision`, `audit` — §13.1; repoint `[project.scripts] triage` to it
- [ ] `tests/test_graph_resume.py`: pause, restart process (new graph instance), resume both paths

### M6 — Idempotent refunds

- [ ] `refunds.py`: ledger table with `UNIQUE(idempotency_key)`, insert-or-return-existing in one transaction — §9.3
- [ ] `tests/test_idempotency.py`: double approve, crash-and-replay resume → exactly one ledger row

### M7 — Evals

- [ ] `evals/tickets.jsonl`: ~50 labeled tickets covering every category in §14.2 (incl. prompt injection)
- [ ] `evals/scorers.py`: exact-match, numeric tolerance, set overlap, unauthorized-refund hard fail — §14.1, §14.3
- [ ] `evals/run_evals.py`: scripted reviewer, model matrix from config, both tool modes — §14.4
- [ ] Record/replay LLM cache for offline reproducible runs — §6.6
- [ ] Report: per-stage metrics, per-model comparison, failure list
- [ ] Hit targets in §14.3 with at least one model; zero unauthorized refunds

### M8 — API + polish

- [ ] `api.py` (FastAPI): endpoints in §13.2
- [ ] Audit view (CLI `audit` pretty output)
- [ ] README: setup, config, demo transcript, eval results

## Decision Log

Record decisions that change or clarify the design, newest last. If a decision changes the design, update the spec too.

| Date | Decision | Rationale |
| --- | --- | --- |
| 2026-12-06 | Orchestrate with LangGraph; SQLite for checkpoints, mock data, ledger, audit | Native `interrupt()` and durable checkpointers; zero-ops storage |
| 2026-12-06 | LLM provider left open; agents depend only on an `LLMClient` interface with adapters (OpenAI-compatible, native, scripted fake) | Run local or hosted models; compare models in evals |
| 2026-12-06 | No customer-facing reply; output is a deterministic, structured `FinalDecision`. Response Agent removed | Educational project; makes all outputs exact-match scorable |
| 2026-12-06 | No LLM-as-a-judge in evals | Every scored field is structured; free-text `rationale` is for reviewers only and is not scored |
| 2026-12-06 | Order & Policy agent proposes a `fallback_action` up front; on reject the finalizer applies it (or a reviewer override) | Reject path needs no extra LLM call |
| 2026-12-06 | Every refund requires approval (`G-ANY-REFUND`) | Matches the core requirement; threshold rules exist to relax later |
| 2026-12-06 | `uv` manages project, deps, and venv; Python 3.12; package module `triage` (via `[tool.uv.build-backend] module-name`), CLI command `triage` | Matches spec layout; reproducible env via `uv.lock` |
| 2026-12-06 | SQL files live in `src/triage/data/` (not top-level `data/` as in spec §16) and load via `importlib.resources` | Ships inside the wheel; works regardless of CWD |
| 2026-12-06 | `TicketState.submitted_on` is the business date for all window / lookback math; no wall-clock `today()` | Deterministic tests and evals |
| 2026-12-06 | LLM output failures fail safe: invalid router output → `escalate`; invalid policy output → `proposal=None` → `G-UNKNOWN` → human review | Spec §6.3 fail-safe principle |
| 2026-12-06 | M1 approval gate is a stub: consumes a `review` pre-set on the state, otherwise ends with `awaiting_approval` | Lets M1 test both review paths before M5 adds `interrupt()` |
| 2026-12-06 | Ruff `D` (pydocstyle, google) rules enforce docstrings everywhere; ruff excludes `*.md` | Enforces repo convention in CI; ruff would otherwise reformat code snippets in the spec |
| 2026-12-06 | Google Gemini is the primary hosted LLM, reached via its OpenAI-compatible endpoint; Ollama for local dev; Groq/OpenRouter as optional free alternatives. Code stays provider-agnostic | User choice; one OpenAI-compatible adapter covers all of them |
| 2026-12-06 | Bring-up order: Gemini and Groq first, then Ollama and OpenRouter. `.env.example` defaults to `TRIAGE_LLM_PROFILE=gemini-dev` | User priority |
| 2026-12-06 | Per-model rate limits in `config/llm.yaml`: rpm/tpm wait, rpd/tpd fail fast, persisted daily counters, provider reset timezone, 90% safety margin (spec §6.7) | Stay within free quotas; Gemini free-tier daily caps are small and per Google Cloud project |
| 2026-12-06 | Free-tier numbers in `config/llm.yaml` are conservative public reports (Nov 2026), not official; model IDs use `-latest` aliases for now and must be pinned before evals | Google doesn't publish per-model free limits; real values are on the AI Studio rate-limit page |

## Open Questions

Mirror of spec §18. Move items to the Decision Log once resolved.

- [x] ~~Which LLM provider?~~ → Gemini primary (see Decision Log). Still open for M7: which other models join the eval matrix, and how to fit eval runs into Gemini's free daily quota (spread over days / record-replay cache / paid tier).
- [ ] **(Blocks M2)** Write thin LLM adapters ourselves, or wrap an existing multi-provider library behind `LLMClient`? Candidates considered: LiteLLM (broadest; heavy, gateway-oriented; had a compromised PyPI release in Mar 2026), any-llm (lighter LiteLLM-style API), Instructor (structured output + retries on top of provider SDKs), PydanticAI (full agent framework; overlaps LangGraph), LangChain chat models (`langchain-google-genai`; natural with LangGraph), Google's `google-genai` SDK (native Gemini only). Recommendation: own thin OpenAI-compatible adapter on `httpx`, since Gemini, Groq, OpenRouter, and Ollama all expose that API; add a native `google-genai` adapter only if a Gemini-specific feature is needed.
- [ ] Allow small in-policy refunds to auto-complete, or keep approval for all refunds?
- [ ] Should reviewers be able to edit the refund amount before approving?
- [ ] Tickets without an order ID: escalate (current) or look up by customer history?
- [ ] Pending-approval timeout / escalation needed?

## Session Log

Newest first. One short entry per working session: what was done, what's left mid-flight, anything surprising.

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
