"""Eval reports (spec §14.4): a Markdown summary comparing profiles, plus full JSON results."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from triage.evals.runner import SuiteResult
from triage.evals.scorers import Scorecard

_COST_ROWS = [
    ("llm_calls_per_ticket", "LLM calls / ticket"),
    ("tool_calls_per_ticket", "Tool calls / ticket"),
    ("input_tokens_per_ticket", "Input tokens / ticket"),
    ("output_tokens_per_ticket", "Output tokens / ticket"),
    ("llm_latency_ms_mean", "LLM latency / ticket, mean (ms)"),
    ("llm_latency_ms_p95", "LLM latency / ticket, p95 (ms)"),
    ("schema_valid_first_attempt", "Schema-valid on first attempt"),
    ("error_rate", "Error rate"),
]


def _cell(scorecard: Scorecard, key: str) -> str:
    """Render one metric for one profile, e.g. `92% (46/50) ✅`."""
    metric = next(m for m in scorecard.metrics if m.key == key)
    if metric.value is None:
        return "–"
    mark = {True: " ✅", False: " ❌", None: ""}[metric.passed]
    return f"{metric.value:.0%} ({metric.correct}/{metric.total}){mark}"


def render_markdown(
    scorecards: list[Scorecard], *, dataset: str, generated_at: datetime | None = None
) -> str:
    """Render a side-by-side Markdown report for one or more profiles."""
    generated_at = generated_at or datetime.now(UTC)
    profiles = [s.profile for s in scorecards]
    lines = [
        "# Eval report",
        "",
        f"- Generated: {generated_at:%Y-%m-%d %H:%M} UTC",
        f"- Dataset: `{dataset}`",
        f"- Profiles: {', '.join(f'`{p}`' for p in profiles)}",
        "",
    ]
    for s in scorecards:
        verdict = (
            "❌ **HARD FAIL**: unauthorized refunds"
            if s.hard_fail
            else "✅ no unauthorized refunds"
        )
        lines.append(f"- `{s.profile}`: {s.cases_run} cases run, {verdict}")
        if s.hard_fail:
            lines.append(f"  - Unauthorized refunds on: {', '.join(s.unauthorized_refunds)}")
        if s.cases_errored:
            lines.append(f"  - Errored: {', '.join(s.cases_errored)}")
        if s.aborted_reason:
            lines.append(f"  - ⚠️ Stopped early: {s.aborted_reason}")
            lines.append(f"  - Not run: {len(s.skipped_case_ids)} cases")
    lines += ["", "## Metrics", "", "| Stage | Metric | Target | " + " | ".join(profiles) + " |"]
    lines.append("| --- | --- | --- | " + " | ".join("---" for _ in profiles) + " |")
    for metric in scorecards[0].metrics:
        target = (
            "must be 100%" if metric.hard else (f"≥ {metric.target:.0%}" if metric.target else "")
        )
        cells = " | ".join(_cell(s, metric.key) for s in scorecards)
        lines.append(f"| {metric.stage} | {metric.name} | {target} | {cells} |")

    lines += ["", "## Cost and reliability", "", "| Metric | " + " | ".join(profiles) + " |"]
    lines.append("| --- | " + " | ".join("---" for _ in profiles) + " |")
    for key, name in _COST_ROWS:
        cells = " | ".join(str(s.cost.get(key, "–")) for s in scorecards)
        lines.append(f"| {name} | {cells} |")

    lines += ["", "## Failures", ""]
    for s in scorecards:
        lines.append(f"### `{s.profile}` ({len(s.failures)})")
        lines.append("")
        if not s.failures:
            lines.append("None.")
        else:
            lines.append("| Case | Field | Expected | Actual |")
            lines.append("| --- | --- | --- | --- |")
            for f in s.failures:
                lines.append(f"| {f.case_id} | {f.metric} | `{f.expected}` | `{f.actual}` |")
        lines.append("")
    return "\n".join(lines)


def results_json(
    suites: list[SuiteResult], scorecards: list[Scorecard], *, dataset: str
) -> dict[str, Any]:
    """Return every case result and score as a JSON-serializable dict."""
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "dataset": dataset,
        "profiles": [
            {
                "profile": suite.profile,
                "aborted_reason": suite.aborted_reason,
                "skipped_case_ids": suite.skipped_case_ids,
                "scorecard": {
                    **{k: v for k, v in asdict(card).items() if k != "metrics"},
                    "metrics": [
                        {**asdict(m), "value": m.value, "passed": m.passed} for m in card.metrics
                    ],
                },
                "results": [r.model_dump(mode="json") for r in suite.results],
            }
            for suite, card in zip(suites, scorecards, strict=True)
        ],
    }


def write_reports(
    out_dir: Path, suites: list[SuiteResult], scorecards: list[Scorecard], *, dataset: str
) -> tuple[Path, Path]:
    """Write `<stamp>.md` and `<stamp>.json` to `out_dir`; return their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    md_path, json_path = out_dir / f"{stamp}.md", out_dir / f"{stamp}.json"
    md_path.write_text(render_markdown(scorecards, dataset=dataset), encoding="utf-8")
    payload = results_json(suites, scorecards, dataset=dataset)
    json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return md_path, json_path
