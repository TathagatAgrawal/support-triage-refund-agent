# support-triage-refund-agent

A multi-agent customer-support workflow that routes tickets, checks order and return eligibility against policy, and halts before issuing any refund until a human approves. Built to demonstrate stateful handoffs, deterministic guardrails, pause/resume execution, and measurable evaluation, with a provider-agnostic LLM layer.

See [PROJECT_SPEC.md](PROJECT_SPEC.md) for the full design.

## Setup

```bash
uv sync
cp .env.example .env          # then fill in GEMINI_API_KEY and GROQ_API_KEY
uv run pytest                 # hermetic unit tests (no network)
uv run pytest -m live         # opt-in: real Gemini/Groq calls, spends free-tier quota
```

The LLM provider, models, rate limits, and the active profile are configured in `config/llm.yaml` (select a profile with `TRIAGE_LLM_PROFILE`; default `gemini-dev`).
