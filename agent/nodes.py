"""LangGraph nodes: analyze → critique → decide → (execute | await human).

Design rule: **the LLM advises, deterministic code acts.** The model produces a
typed diagnosis (``agent/schemas.py``) that is shown to humans and used to gate
autonomy, but the command OpenSRE executes always comes from
``plan_remediation()`` — a fixed mapping from the alert to an allow-listed
action that the guardrail validates before it runs. A prompt-injected or
hallucinating model can therefore lower confidence or mislead a reader, but it
cannot choose what gets executed.
"""

import logging
from datetime import datetime, UTC
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Tuple, Type, TypeVar

from pydantic import BaseModel

from agent import prompts
from agent.guardrails import RemediationGuardrail
from agent.metrics import record_outcome
from agent.schemas import AuditVerdict, RootCauseAnalysis
from agent.state import IncidentState, Metric
from config import config
from llm import get_provider
from llm.base import LLMResponse, StructuredOutputError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Substrings in a tool's result that mean the action did NOT succeed.
_FAILURE_MARKERS = (
    "BLOCKED BY SAFETY GUARDRAIL",
    "kubectl error",
    "kubectl not found",
    "kubectl timed out",
    "Failed to kill queries",
)

# Diagnostic text is capped before it is sent to the model.
_MAX_DIAGNOSTIC_CHARS = 4000


# ── LLM seams (monkeypatched in tests) ───────────────────────────────────────


def _complete(system: str, user: str, max_tokens: int = 1024) -> str:
    """Plain-text completion from the active provider."""
    return get_provider().complete(system=system, user=user, max_tokens=max_tokens)


def _structured(
    system: str, user: str, output_model: Type[T], max_tokens: int = 1024
) -> Tuple[T, LLMResponse]:
    """Schema-validated completion from the active provider."""
    return get_provider().structured(system, user, output_model, max_tokens)


def _is_mock() -> bool:
    """True when the active provider is configured with the mock_key sentinel."""
    return get_provider().is_mock


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _add_usage(state: IncidentState, response: LLMResponse) -> None:
    state["llm_input_tokens"] = (state.get("llm_input_tokens") or 0) + (
        response.input_tokens
    )
    state["llm_output_tokens"] = (state.get("llm_output_tokens") or 0) + (
        response.output_tokens
    )


@lru_cache(maxsize=4)
def _store(db_path: str):
    """One IncidentStore per DB path (avoids re-running schema checks per call)."""
    from storage.incidents import IncidentStore

    return IncidentStore(db_path)


# ── Remediation planning ─────────────────────────────────────────────────────

RemediationStep = Tuple[str, Callable[[], str]]


def _split_k8s_host(host: str) -> Tuple[str, str]:
    """Split a Kubernetes monitor host "namespace/pod" into (namespace, pod)."""
    if "/" in host:
        namespace, pod = host.split("/", 1)
        return namespace, pod
    return config.remediation_namespace, host


def plan_remediation(metric: Metric) -> List[RemediationStep]:
    """
    Decide the exact, deterministic action(s) for an incident.

    Returns ``(command_string, runner)`` pairs. The command string is what the
    guardrail validates and what approvers are shown; the runner performs it.
    """
    from tools.db_tools import kill_slow_queries
    from tools.k8s_tools import restart_pod, rollout_restart, scale_deployment

    source = metric["source"]
    deployment = config.remediation_deployment
    namespace = config.remediation_namespace

    if source == "cpu":
        replicas = config.cpu_scale_replicas
        return [
            (
                f"kubectl scale deployment {deployment} --replicas={replicas} "
                f"-n {namespace}",
                lambda: scale_deployment(deployment, replicas, namespace),
            )
        ]
    if source == "memory":
        return [
            (
                f"kubectl rollout restart deployment/{deployment} -n {namespace}",
                lambda: rollout_restart(deployment, namespace),
            )
        ]
    if source == "kubernetes":
        pod_ns, pod = _split_k8s_host(metric["host"])
        return [
            (
                f"kubectl delete pod {pod} -n {pod_ns}",
                lambda: restart_pod(pod, pod_ns),
            )
        ]
    if source == "database":
        return [
            (
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE <client query running longer than "
                f"{config.slow_query_threshold_ms} ms>",
                kill_slow_queries,
            )
        ]
    return []


def describe_plan(metric: Metric) -> str:
    plan = plan_remediation(metric)
    if not plan:
        return "No automated remediation available — manual follow-up required."
    return " ; then ".join(command for command, _ in plan)


def collect_diagnostics(metric: Metric) -> str:
    """Gather live diagnostic text (pod logs / slow queries) for the LLM."""
    try:
        if metric["source"] == "kubernetes":
            from tools.k8s_tools import get_pod_logs

            namespace, pod = _split_k8s_host(metric["host"])
            return f"kubectl logs {pod} -n {namespace} --tail=30\n" + get_pod_logs(
                pod, namespace, tail=30
            )
        if metric["source"] == "database":
            from tools.db_tools import get_slow_queries

            queries = get_slow_queries()[:5]
            return "\n".join(
                f"pid {q['pid']} ({q['duration_ms']:.0f} ms): {str(q['query'])[:300]}"
                for q in queries
            )
    except Exception as e:
        logger.warning("Failed to gather diagnostic context: %s", e)
    return ""


def _past_incidents_context(metric: Metric) -> str:
    """Similar resolved incidents (local RAG), as untrusted context."""
    try:
        past = _store(config.db_path).get_similar_resolved(
            metric["source"], metric["name"], limit=3
        )
    except Exception as e:
        logger.warning("Failed to fetch past resolved incidents for RAG: %s", e)
        return ""
    if not past:
        return ""
    lines = [
        f"[{i}] root cause: {p.get('root_cause') or 'N/A'} | "
        f"action executed: {p.get('action_taken') or 'N/A'}"
        for i, p in enumerate(past, 1)
    ]
    return "\n\nSimilar resolved incidents:\n" + prompts.untrusted(
        "past_incidents", "\n".join(lines)
    )


# ── Graph nodes ──────────────────────────────────────────────────────────────


def analyze_root_cause(state: IncidentState) -> IncidentState:
    """Ask the LLM for a typed root-cause analysis of the incident."""
    metric = state["metric"]
    state["planned_action"] = describe_plan(metric)
    state["prompt_version"] = prompts.PROMPT_VERSION

    diagnostics = state.get("diagnostics")
    if diagnostics is None:
        diagnostics = collect_diagnostics(metric)
    diagnostics = (diagnostics or "")[-_MAX_DIAGNOSTIC_CHARS:]
    state["diagnostics"] = diagnostics

    user_message = f"""Incident on host: {metric['host']}
Source: {metric['source']}
Metric: {metric['name']} = {metric['value']} {metric['unit']} (threshold: {metric['threshold']} {metric['unit']})
Severity: {state['severity']}
Detected at: {metric['timestamp']}
Pre-approved automated action OpenSRE will run if a human approves: {state['planned_action']}

Diagnostic data:
{prompts.untrusted("diagnostics", diagnostics or "(none collected)")}{_past_incidents_context(metric)}

Diagnose this incident."""

    try:
        from agent.metrics import CLAUDE_LATENCY

        with CLAUDE_LATENCY.time():
            analysis, usage = _structured(
                prompts.RCA_SYSTEM, user_message, RootCauseAnalysis, max_tokens=1024
            )
        _add_usage(state, usage)
        state["root_cause"] = analysis.root_cause
        state["root_cause_category"] = analysis.category
        state["evidence"] = list(analysis.evidence)
        state["recommended_action"] = analysis.recommended_action
    except Exception as e:
        if isinstance(e, StructuredOutputError) and e.response is not None:
            _add_usage(state, e.response)
        logger.error("Root cause analysis failed: %s", e)
        state["root_cause"] = "Analysis unavailable — LLM provider error."
        state["root_cause_category"] = "unknown"
        state["evidence"] = []
        state["recommended_action"] = "Manual investigation required."

    state["status"] = "awaiting_approval"
    state["updated_at"] = _now()
    return state


def critique_remediation(state: IncidentState) -> IncidentState:
    """
    Self-reflection node: a separate auditor prompt scores the diagnosis and the
    planned command. Deterministic guardrail checks run first, for every provider.
    """
    recommended_action = state.get("recommended_action") or ""
    min_confidence = config.auto_approve_min_confidence

    if not recommended_action or recommended_action == "Manual investigation required.":
        state["confidence_score"] = 0
        state["critique"] = "No recommended action was generated."
        state["status"] = "awaiting_approval"
        state["updated_at"] = _now()
        return state

    # 1. Deterministic pre-check: destructive advice means the analysis can't be
    #    trusted — no LLM call needed to reject it.
    is_safe, reason = RemediationGuardrail.validate_recommendation(recommended_action)
    if not is_safe:
        state["confidence_score"] = 0
        state["critique"] = f"Recommendation rejected by guardrails: {reason}"
        state["status"] = "awaiting_approval"
        state["updated_at"] = _now()
        return state

    # 2. LLM audit (typed verdict).
    metric = state["metric"]
    evidence = "\n".join(f"- {e}" for e in (state.get("evidence") or [])) or "(none)"
    user_message = f"""Incident host: {metric['host']}
Metric: {metric['name']} = {metric['value']} {metric['unit']} (threshold {metric['threshold']})
Severity: {state['severity']}

Proposed root cause ({state.get('root_cause_category') or 'unknown'}): {state.get('root_cause') or ''}
Cited evidence:
{prompts.untrusted("cited_evidence", evidence)}
Engineer's recommendation: {recommended_action}
Command OpenSRE will actually execute: {state.get('planned_action') or 'N/A'}

Diagnostic data the engineer saw:
{prompts.untrusted("diagnostics", state.get("diagnostics") or "(none)")}"""

    try:
        verdict, usage = _structured(
            prompts.AUDIT_SYSTEM, user_message, AuditVerdict, max_tokens=512
        )
        _add_usage(state, usage)
        score = verdict.confidence_score
        notes = [verdict.critique]
        if not verdict.planned_action_addresses_root_cause:
            notes.append("Auditor: planned command does not address the root cause.")
        if not verdict.safe_to_automate:
            notes.append("Auditor: not safe to automate.")
        if not (
            verdict.safe_to_automate and verdict.planned_action_addresses_root_cause
        ):
            # Never allow autonomy when the auditor has a concrete objection.
            score = min(score, min_confidence - 1)
        state["confidence_score"] = max(0, score)
        state["critique"] = " ".join(notes)
    except Exception as e:
        if isinstance(e, StructuredOutputError) and e.response is not None:
            _add_usage(state, e.response)
        logger.error("Self-critique auditing failed: %s", e)
        state["confidence_score"] = 0
        state["critique"] = "Auditing failed — LLM provider error."

    if state["confidence_score"] < min_confidence:
        logger.info(
            "Audit confidence for incident %s is %d (< %d) — human approval required.",
            state["incident_id"],
            state["confidence_score"],
            min_confidence,
        )
        state["status"] = "awaiting_approval"

    state["updated_at"] = _now()
    return state


def decide_action(state: IncidentState) -> IncidentState:
    """
    Decide whether the agent may act autonomously or must escalate to a human.

    Default posture is SAFE: unless ``AUTO_REMEDIATE`` is explicitly enabled,
    every incident requires human approval. When auto-remediation is enabled
    (simulation mode only), the agent may act on its own *only* when the
    incident is non-critical AND the self-critique confidence score clears the
    configured threshold.
    """
    severity = state["severity"]
    confidence = state.get("confidence_score")
    high_confidence = (
        confidence is not None and confidence >= config.auto_approve_min_confidence
    )

    auto_ok = (
        config.simulation_mode
        and config.auto_remediate
        and severity != "critical"
        and high_confidence
    )

    if auto_ok:
        state["human_approved"] = True
        state["status"] = "acting"
        logger.info(
            "Incident %s auto-approved (severity=%s, confidence=%s) — acting autonomously.",
            state["incident_id"],
            severity,
            confidence,
        )
    else:
        state["status"] = "awaiting_approval"

    state["updated_at"] = _now()
    return state


def _block(state: IncidentState, reason: str) -> IncidentState:
    logger.warning(
        "Incident %s remediation blocked by guardrails: %s",
        state["incident_id"],
        reason,
    )
    state["action_taken"] = f"BLOCKED BY SAFETY GUARDRAIL: {reason}"
    state["status"] = "ignored"
    state["updated_at"] = _now()
    record_outcome(state, "blocked")
    return state


def execute_action(state: IncidentState) -> IncidentState:
    """Validate and execute the planned remediation for this incident."""
    metric = state["metric"]

    # 1. Safety guardrails. The LLM's advice is screened for destructive intent
    #    (a sign the analysis has gone wrong), and every command that will
    #    ACTUALLY run is validated strictly.
    ok, reason = RemediationGuardrail.validate_recommendation(
        state.get("recommended_action") or ""
    )
    if not ok:
        return _block(state, f"{reason} (in recommended action)")

    plan = plan_remediation(metric)
    for command, _ in plan:
        ok, reason = RemediationGuardrail.validate_command(command)
        if not ok:
            return _block(state, f"{reason} (command: {command})")

    if not plan:
        state["action_taken"] = (
            f"No automated remediation defined for source '{metric['source']}' — "
            "manual follow-up required."
        )
        state["status"] = "ignored"
        state["updated_at"] = _now()
        record_outcome(state, "no_action")
        return state

    # 2. Execute
    from agent.metrics import ACTION_DURATION

    action_log = []
    with ACTION_DURATION.time():
        for _, run in plan:
            action_log.append(run())

    state["action_taken"] = "; ".join(action_log)
    state["updated_at"] = _now()

    failed = any(marker in entry for entry in action_log for marker in _FAILURE_MARKERS)
    if failed:
        # Leave the incident open so a human can investigate and re-approve.
        logger.error(
            "Incident %s remediation failed: %s",
            state["incident_id"],
            state["action_taken"],
        )
        state["status"] = "awaiting_approval"
        state["human_approved"] = None
        record_outcome(state, "failed")
        return state

    state["status"] = "resolved"
    record_outcome(state, "resolved")

    # Record MTTR (creation -> resolution).
    try:
        from agent.metrics import observe_resolution

        observe_resolution(state["created_at"])
    except Exception as e:  # pragma: no cover - metrics are best-effort
        logger.debug("Failed to record resolution metric: %s", e)

    # 3. Generate SRE Post-Mortem Report
    _generate_post_mortem(state)

    return state


def mark_ignored(state: IncidentState) -> IncidentState:
    state["status"] = "ignored"
    state["action_taken"] = "Human chose to ignore this incident."
    state["updated_at"] = _now()
    record_outcome(state, "ignored")
    return state


def _template_post_mortem(state: IncidentState) -> str:
    metric = state["metric"]
    evidence = "\n".join(f"- {e}" for e in (state.get("evidence") or [])) or "- None"
    return f"""# SRE Post-Mortem Report (Blameless)
## Incident ID: {state['incident_id']}

### 1. Executive Summary
On {state['created_at']}, an incident of **{state['severity'].upper()}** severity was detected on host `{metric['host']}`. The metric `{metric['name']}` breached its threshold of {metric['threshold']} {metric['unit']} with a value of {metric['value']} {metric['unit']}. The incident was resolved automatically or via engineer approval.

### 2. Timeline
* **{state['created_at']}**: Incident detected by OpenSRE monitor loop.
* **{state['created_at']}** (approx): Root cause analyzed and action recommendations generated.
* **{state['updated_at']}**: Remediation executed / incident closed.

### 3. Root Cause Analysis (RCA)
**Category**: {state.get('root_cause_category') or 'unknown'}

**Assessment**:
{state.get('root_cause') or 'No root cause assessment available.'}

**Evidence**:
{evidence}

### 4. Remediation Executed
* **Action Recommended**: `{state.get('recommended_action') or 'None'}`
* **Action Executed**: `{state.get('action_taken') or 'No actions logged.'}`
* **Result**: Incident resolved.

### 5. Prevention & Action Items
- [ ] Monitor thresholds adjustments if necessary.
- [ ] Implement permanent infrastructure patch to resolve root cause.
- [ ] Conduct team review of this automated remediation flow.
"""


def _generate_post_mortem(state: IncidentState) -> str:
    """Generate a structured SRE post-mortem report and save it to disk."""
    metric = state["metric"]
    incident_id = state["incident_id"]

    user_message = f"""Incident ID: {incident_id}
Metric: {metric['name']}
Breach Value: {metric['value']} {metric['unit']} (Threshold: {metric['threshold']})
Host: {metric['host']}
Severity: {state['severity']}
Root Cause ({state.get('root_cause_category') or 'unknown'}): {state.get('root_cause') or 'Unknown'}
Evidence: {'; '.join(state.get('evidence') or []) or 'N/A'}
Action Executed: {state.get('action_taken') or 'N/A'}
Status: {state['status']}
Created At: {state['created_at']}
Resolved At: {state['updated_at']}
"""

    if _is_mock():
        # Offline / test mode: never attempt a network call with the mock key.
        post_mortem_content = _template_post_mortem(state)
    else:
        try:
            post_mortem_content = _complete(
                prompts.POST_MORTEM_SYSTEM, user_message, max_tokens=1500
            )
        except Exception as e:
            logger.warning(
                "Could not generate SRE post-mortem via the LLM provider: %s. Falling back to template.",
                e,
            )
            post_mortem_content = _template_post_mortem(state)

    try:
        post_mortem_dir = Path(config.post_mortem_dir)
        post_mortem_dir.mkdir(parents=True, exist_ok=True)
        file_path = post_mortem_dir / f"incident_{incident_id}.md"
        file_path.write_text(post_mortem_content, encoding="utf-8")
        logger.info("Saved SRE post-mortem to %s", file_path)
        return str(file_path)
    except Exception as e:
        logger.error("Failed to save post-mortem to disk: %s", e)
        return ""
