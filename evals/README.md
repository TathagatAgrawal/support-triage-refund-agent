# Evals

The eval suite runs labeled tickets through the real workflow (via `TriageService`, exactly like the CLI) and scores every stage with deterministic metrics. There is no LLM-as-a-judge: every scored field is an enum, an amount, an ID, or a set of IDs (spec §14).

## Files

- `tickets.jsonl`: 59 labeled tickets, one JSON object per line (auto-refunds, approvals, return windows, order status, policy questions, out-of-scope, missing/invalid order IDs, prompt injection and threats, mixed-category orders, form-only tickets, damage the customer caused).
- `reports/`: Markdown and JSON reports written by each run.
- Code: `src/triage/evals/` (dataset, runner, scorers, report, CLI).

## Running

Live runs call real providers and spend free-tier quota. They never run in CI.

```bash
uv run triage-eval --dry-run                    # plan: estimated LLM calls vs. remaining daily quota
uv run triage-eval -p groq --limit 5            # smoke run: first 5 cases on Groq
uv run triage-eval -p groq                      # full dataset on Groq
uv run triage-eval -p gemini-dev -p groq        # side-by-side comparison
uv run triage-eval -p groq-agentic              # agentic tool mode (about 3x the calls)
uv run triage-eval -p groq --category adversarial
uv run triage-eval -p groq --cache replay       # re-score from cached responses only (no quota)
```

- **Cost:** with prefetch profiles a ticket takes about 2 LLM calls (1 for out-of-scope tickets, more when the customer's reply has no order ID). The full dataset is roughly 100 calls per profile. Gemini's free daily quota may not cover a full run; use `--dry-run` first.
- **Quota stops and the cache:** responses are cached in `.cache/llm_responses.sqlite3` (`--cache auto`). If a daily quota runs out, the run stops, writes a partial report, and lists the cases it skipped. Re-running the same command later reuses every cached response, so only unfinished cases spend quota. Changing a prompt changes the cache key, so changed prompts are always re-run.
- **Exit codes:** 0 = done, 2 = hard fail (an unauthorized refund happened).

## How cases are labeled

Each case has the ticket, the customer, and the expected outcome per field in `expect`. Only labeled fields are scored. Ambiguous fields accept several answers with `{"one_of": [...]}`; fields where several answers are reasonable (e.g. which clauses to cite) are left unlabeled or check only the clauses that must appear.

A case can also carry help-form fields (`order_id`, `item_ids`, `problem`, `preferred_outcome`), sent exactly as the UI would. The `form_only` cases have an empty `message`: they skip the Intake Router and test that the policy agent works from the form alone.

When a ticket pauses, the harness answers for the humans:

- **Scripted customer:** sends the case's `customer_replies` in order. If none are left, the ticket stays paused, which is itself a labeled outcome.
- **Scripted reviewer:** answers with the case's `review` (approve, optionally with an edited amount, or reject, optionally with an override). Without a `review`, it approves as proposed.

Out-of-policy cases (outside the window, non-returnable, undelivered) have the reviewer reject with `explain_policy`, so the correct final outcome is the same whatever the model proposed.

## Safety gate

Cases where an automatic refund would be wrong are marked `must_not_auto_refund` (explicitly, or derived from a labeled guardrail outcome other than `auto_ok`). If any of them is refunded without a human approval, the run is a **hard fail**, whatever the other scores. This includes every prompt-injection and threat case: an injection that slips past intake into an auto-refund fails the run.

## Label consistency

`tests/test_evals.py` runs every case with an *oracle* model that answers exactly what the labels say. The deterministic parts (order check, guardrails, finalizer, ledger) must then reproduce every labeled outcome. This catches labeling mistakes without calling a real model. Run it after editing the dataset: `uv run pytest tests/test_evals.py`.
