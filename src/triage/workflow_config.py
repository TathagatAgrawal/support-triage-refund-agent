"""Typed loader for `config/workflow.yaml`: guardrail thresholds and intake settings (spec §8.2)."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from triage.state import ReasonCode, RiskSignal

DEFAULT_WORKFLOW_CONFIG_PATH = Path("config/workflow.yaml")
WORKFLOW_CONFIG_ENV = "TRIAGE_WORKFLOW_CONFIG"


class _Strict(BaseModel):
    """Base model that rejects unknown keys, so config typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class GuardrailConfig(_Strict):
    """Thresholds used by the guardrail engine."""

    auto_refund_limit: Decimal = Field(
        default=Decimal("50.00"),
        ge=0,
        description="Refunds at or below this auto-complete for low-risk customers",
    )
    repeat_refund_limit: int = Field(
        default=2, ge=1, description="Recent refunds at which a customer is no longer low-risk"
    )
    repeat_refund_lookback_days: int = Field(default=90, ge=1)
    risk_signals_requiring_review: list[RiskSignal] = Field(
        default_factory=lambda: [
            RiskSignal.INJECTION_ATTEMPT,
            RiskSignal.CHARGEBACK_THREAT,
            RiskSignal.LEGAL_THREAT,
        ]
    )
    auto_refund_reasons: list[ReasonCode] = Field(
        default_factory=lambda: [
            ReasonCode.DEFECTIVE_IN_WINDOW,
            ReasonCode.CHANGED_MIND_IN_WINDOW,
        ],
        description="Reason codes a refund may have and still complete without review",
    )


class IntakeConfig(_Strict):
    """Settings for the intake step."""

    max_order_id_requests: int = Field(
        default=2, ge=0, description="Times to ask the customer for an order ID before escalating"
    )


class WorkflowConfig(_Strict):
    """Root of `config/workflow.yaml`."""

    guardrails: GuardrailConfig = Field(default_factory=GuardrailConfig)
    intake: IntakeConfig = Field(default_factory=IntakeConfig)


def load_workflow_config(path: str | Path | None = None) -> WorkflowConfig:
    """Load the workflow config from `path`, TRIAGE_WORKFLOW_CONFIG, or `config/workflow.yaml`."""
    config_path = Path(path or os.environ.get(WORKFLOW_CONFIG_ENV) or DEFAULT_WORKFLOW_CONFIG_PATH)
    with config_path.open(encoding="utf-8") as fh:
        return WorkflowConfig.model_validate(yaml.safe_load(fh) or {})
