# Agent Instructions

## Start here

1. Read [PROJECT_SPEC.md](PROJECT_SPEC.md) for the design.
2. Read [PROGRESS.md](PROGRESS.md) for current status and the **Next Up** list, then continue from there.
3. Before ending a session, update `PROGRESS.md` (status snapshot, next up, checklist, session log, and decision log if anything was decided).

## Tooling

- Use `uv` for everything: `uv sync`, `uv add <pkg>` / `uv add --dev <pkg>`, `uv run <cmd>`. Do not use `pip` or create virtual environments manually.
- Tests: `uv run pytest`. Lint/format: `uv run ruff check .` and `uv run ruff format .`.
- Live LLM tests: `uv run pytest -m live` calls real Gemini/Groq and spends the user's free quota (needs keys in `.env`). They are excluded from the default run, CI runs `pytest -m "not live"`, and `tests/live/conftest.py` skips them whenever `CI` is set. Run them only when the user asks or when verifying provider behavior.
- The package lives in `src/triage/`; the CLI entry point is `triage` (`uv run triage`).

## Conventions

- Every `.py` file has a module docstring, and every function/method (including private helpers and tests) has a docstring.
- Maximum line length is 100 characters (`line-length = 100` in `pyproject.toml`). `ruff format` wraps code; `ruff check` (rule E501) also catches long docstrings, comments, and strings, which must be shortened or rewrapped by hand. CI runs both.
- Markdown prose is never hard-wrapped: one line per paragraph or list item.
- Do not add AI-attribution trailers (e.g. `Co-Authored-By`) to commits or anywhere in the codebase.
- Keep the LLM layer provider-agnostic: agents import only from `triage.llm`, never a vendor SDK.
- Guardrails, refund execution, and decision finalization stay deterministic (no LLM calls).
- Tests must not call real models; use the scripted fake adapter.
- Never commit `.env` or API keys. Add new env vars to `.env.example`; LLM providers, models, rate limits, and profiles live in `config/llm.yaml`.
