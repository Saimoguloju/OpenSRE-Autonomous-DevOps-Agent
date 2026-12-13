"""Typed contracts for every LLM output in the pipeline.

The models are sent to the provider as JSON Schema (forced tool use on
Anthropic, ``response_format`` on OpenAI, JSON mode on Gemini) and every reply
is validated before it touches incident state. Nothing an LLM returns is ever
executed: these fields are advisory and shown to humans; the commands OpenSRE
runs come from the deterministic planner in ``agent/nodes.py``.
"""

from typing import List, Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal[
    "resource_exhaustion",  # OOM, CPU saturation, disk/pool exhaustion
    "application_bug",  # crash, panic, unhandled exception, infinite loop
    "bad_deploy_or_config",  # missing env var, bad flag, broken release
    "dependency_failure",  # downstream DB/API/DNS unavailable
    "database_performance",  # slow query, missing index, lock contention
    "traffic_spike",  # legitimate load increase
    "unknown",
]


class RootCauseAnalysis(BaseModel):
    """Output of the root-cause analysis step."""

    model_config = ConfigDict(extra="forbid")

    root_cause: str = Field(
        description="One or two sentences naming the most likely root cause."
    )
    category: Category = Field(description="Best-fit category for the root cause.")
    evidence: List[str] = Field(
        description=(
            "Up to 3 short facts from the metric or diagnostic data that support "
            "the root cause. Quote log lines exactly. Empty if there is no evidence."
        ),
        max_length=5,
    )
    recommended_action: str = Field(
        description=(
            "The specific next step an SRE should take. Advisory only — "
            "OpenSRE never executes this text."
        )
    )
    risk_level: Literal["low", "medium", "high"] = Field(
        description="Risk of the recommended action."
    )
    estimated_fix_minutes: int = Field(ge=0, le=10080)

    @classmethod
    def mock(cls, prompt: str = "") -> "RootCauseAnalysis":
        """Deterministic offline output (mock_key mode)."""
        return cls(
            root_cause="[MOCK] Simulated analysis — no LLM provider was called.",
            category="unknown",
            evidence=[],
            recommended_action="Review and run the planned automated remediation.",
            risk_level="low",
            estimated_fix_minutes=5,
        )


class AuditVerdict(BaseModel):
    """Output of the self-critique / auditor step."""

    model_config = ConfigDict(extra="forbid")

    confidence_score: int = Field(
        ge=0,
        le=100,
        description="How confident you are that the root cause is right AND the "
        "planned command is a safe, appropriate fix (0-100).",
    )
    planned_action_addresses_root_cause: bool = Field(
        description="Whether the command OpenSRE will execute plausibly fixes "
        "the identified root cause."
    )
    safe_to_automate: bool = Field(
        description="Whether running the planned command WITHOUT a human is safe."
    )
    critique: str = Field(description="One or two sentences explaining the score.")

    @classmethod
    def mock(cls, prompt: str = "") -> "AuditVerdict":
        return cls(
            confidence_score=95,
            planned_action_addresses_root_cause=True,
            safe_to_automate=True,
            critique="[MOCK AUDIT] Guardrail checks passed; approved "
            "(offline mode — no LLM provider was called).",
        )


class JudgeVerdict(BaseModel):
    """LLM-as-judge grading used by the eval harness."""

    model_config = ConfigDict(extra="forbid")

    score: int = Field(
        ge=1,
        le=5,
        description="1 = wrong or harmful, 3 = partially right, 5 = matches the "
        "reference root cause and gives a sound next step.",
    )
    reasoning: str = Field(description="One or two sentences justifying the score.")

    @classmethod
    def mock(cls, prompt: str = "") -> "JudgeVerdict":
        return cls(score=3, reasoning="[MOCK JUDGE] Offline mode.")
