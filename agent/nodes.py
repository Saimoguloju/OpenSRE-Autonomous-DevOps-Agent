import logging
import re
from datetime import datetime, UTC
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Tuple

from agent.guardrails import RemediationGuardrail
from agent.metrics import record_outcome
from agent.state import IncidentState, Metric
from config import config
from llm import get_provider

logger = logging.getLogger(__name__)

# Substrings in a tool's result that mean the action did NOT succeed.
_FAILURE_MARKERS = (
    "BLOCKED BY SAFETY GUARDRAIL",
    "kubectl error",
    "kubectl not found",
    "kubectl timed out",
    "Failed to kill queries",
)


# Canned response used when the provider is configured with the "mock_key"
# sentinel, so simulation / dry runs never send requests to a real API.
_MOCK_ANALYSIS = (
    "ROOT CAUSE: [MOCK] Simulated analysis — no LLM provider was called.\n"
    "RECOMMENDED ACTION: Review and run the planned automated remediation.\n"
    "RISK LEVEL: low\n"
    "ESTIMATED FIX TIME: 5 minutes"
)


def _complete(system: str, user: str, max_tokens: int = 1024) -> str:
    """Send a prompt to the active LLM provider and return its text response."""
    provider = get_provider()
    if provider.is_mock:
        return _MOCK_ANALYSIS
    return provider.complete(system=system, user=user, max_tokens=max_tokens)


def _is_mock() -> bool:
    """True when the active provider is configured with the mock_key sentinel."""
    return get_provider().is_mock


def _now() -> str:
    return datetime.now(UTC).isoformat()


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


def _gather_context(metric: Metric) -> str:
    """Collect live diagnostic context (pod logs / slow queries) for the LLM."""
    try:
        if metric["source"] == "kubernetes":
            from tools.k8s_tools import get_pod_logs

            namespace, pod = _split_k8s_host(metric["host"])
            logs = get_pod_logs(pod, namespace, tail=30)
            return f"\n\n=== RECENT POD LOGS ({namespace}/{pod}) ===\n{logs[-3000:]}\n"
        if metric["source"] == "database":
            from tools.db_tools import get_slow_queries

            queries = get_slow_queries()[:5]
            if queries:
                lines = [
                    f"- pid {q['pid']} ({q['duration_ms']:.0f} ms): {str(q['query'])[:200]}"
                    for q in queries
                ]
                return "\n\n=== CURRENT SLOW QUERIES ===\n" + "\n".join(lines) + "\n"
    except Exception as e:
        logger.warning("Failed to gather diagnostic context: %s", e)
    return ""


# ── Graph nodes ──────────────────────────────────────────────────────────────


def analyze_root_cause(state: IncidentState) -> IncidentState:
    """Call the LLM to analyze the incident and suggest a fix."""
    metric = state["metric"]
    state["planned_action"] = describe_plan(metric)

    # Local SRE RAG: Fetch similar past resolved incidents to feed as context
    past_context = ""
    try:
        past_incidents = _store(config.db_path).get_similar_resolved(
            metric["source"], metric["name"], limit=3
        )
        if past_incidents:
            past_context = (
                "\n\n=== PAST SIMILAR RESOLVED INCIDENTS (HISTORICAL CONTEXT) ===\n"
            )
            for idx, past in enumerate(past_incidents, 1):
                past_context += f"[{idx}] Incident ID: {past['incident_id']}\n"
                past_context += f"    Root Cause: {past.get('root_cause') or 'N/A'}\n"
                past_context += f"    Remediation Action Executed: {past.get('action_taken') or 'N/A'}\n"
            past_context += (
                "===========================================================\n"
            )
    except Exception as e:
        logger.warning("Failed to fetch past resolved incidents for RAG: %s", e)

    diagnostics = _gather_context(metric)

    system_prompt = """You are OpenSRE, an expert Site Reliability Engineer AI.
Your job is to analyze infrastructure incidents, identify root causes, and recommend specific remediation actions.
Be concise and actionable. Format your response as:

ROOT CAUSE: <one sentence>
RECOMMENDED ACTION: <specific command or step>
RISK LEVEL: <low|medium|high>
ESTIMATED FIX TIME: <duration>"""

    user_message = f"""Incident detected on host: {metric['host']}

Metric: {metric['name']}
Value: {metric['value']} {metric['unit']} (threshold: {metric['threshold']} {metric['unit']})
Source: {metric['source']}
Detected at: {metric['timestamp']}
Severity: {state['severity']}
Automated action OpenSRE will run if approved: {state['planned_action']}{diagnostics}{past_context}

Analyze this incident and provide your root cause assessment and recommended action. If past similar incidents are listed, use them as guidance to maintain remediation consistency."""

    try:
        from agent.metrics import CLAUDE_LATENCY

        with CLAUDE_LATENCY.time():
            analysis = _complete(system_prompt, user_message, max_tokens=512)

        # Robust regex-based parsing to handle bold tags and spacing variations from the model
        rc_match = re.search(r"ROOT\s*CAUSE:\s*(.*)", analysis, re.IGNORECASE)
        ra_match = re.search(r"RECOMMENDED\s*ACTION:\s*(.*)", analysis, re.IGNORECASE)

        root_cause = rc_match.group(1).strip() if rc_match else ""
        recommended_action = ra_match.group(1).strip() if ra_match else ""

        # Remove markdown decorations (bold markup/backticks)
        if root_cause:
            root_cause = root_cause.replace("**", "").replace("`", "").strip()
        if recommended_action:
            recommended_action = (
                recommended_action.replace("**", "").replace("`", "").strip()
            )

        state["root_cause"] = root_cause or analysis[:200]
        state["recommended_action"] = (
            recommended_action or "Manual investigation required."
        )
    except Exception as e:
        logger.error("Root cause analysis failed: %s", e)
        state["root_cause"] = "Analysis unavailable — LLM provider error."
        state["recommended_action"] = "Manual investigation required."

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
    configured threshold — tying the decision to the ``critique_remediation``
    node's audit instead of severity alone.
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
    return f"""# SRE Post-Mortem Report (Blameless)
## Incident ID: {state['incident_id']}

### 1. Executive Summary
On {state['created_at']}, an incident of **{state['severity'].upper()}** severity was detected on host `{metric['host']}`. The metric `{metric['name']}` breached its threshold of {metric['threshold']} {metric['unit']} with a value of {metric['value']} {metric['unit']}. The incident was resolved automatically or via engineer approval.

### 2. Timeline
* **{state['created_at']}**: Incident detected by OpenSRE monitor loop.
* **{state['created_at']}** (approx): Root cause analyzed and action recommendations generated.
* **{state['updated_at']}**: Remediation executed / incident closed.

### 3. Root Cause Analysis (RCA)
**Assessment**:
{state.get('root_cause') or 'No root cause assessment available.'}

### 4. Remediation Executed
* **Action Recommended**: `{state.get('recommended_action') or 'None'}`
* **Action Log**: `{state.get('action_taken') or 'No actions logged.'}`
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

    system_prompt = """You are OpenSRE, an expert SRE Post-Mortem Writer.
Your job is to write a detailed, blameless SRE Post-Mortem Report in Markdown format based on the incident state.
The report must include sections:
1. Executive Summary
2. Incident Details & Timeline
3. Root Cause Analysis (5 Whys or similar logical explanation)
4. Remediation Executed
5. Prevention & Action Items (what we should do to avoid this in the future)

Be professional and technical."""

    user_message = f"""Incident ID: {incident_id}
Metric: {metric['name']}
Breach Value: {metric['value']} {metric['unit']} (Threshold: {metric['threshold']})
Host: {metric['host']}
Severity: {state['severity']}
Root Cause Identified: {state.get('root_cause') or 'Unknown'}
Action Executed: {state.get('action_taken') or 'N/A'}
Status: {state['status']}
Created At: {state['created_at']}
Resolved At: {state['updated_at']}
"""

    post_mortem_content = ""
    if _is_mock():
        # Offline / test mode: never attempt a network call with the mock key.
        post_mortem_content = _template_post_mortem(state)
    else:
        try:
            post_mortem_content = _complete(
                system_prompt, user_message, max_tokens=1024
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


def critique_remediation(state: IncidentState) -> IncidentState:
    """
    Self-reflection node: audits the recommended action using a separate auditor prompt.
    Scores confidence and writes critique notes.
    """
    recommended_action = state.get("recommended_action", "")
    root_cause = state.get("root_cause", "")
    metric = state["metric"]
    min_confidence = config.auto_approve_min_confidence

    if not recommended_action or recommended_action == "Manual investigation required.":
        state["confidence_score"] = 0
        state["critique"] = "No recommended action was generated."
        state["status"] = "awaiting_approval"
        state["updated_at"] = _now()
        return state

    # Mock evaluation for simulation / unit tests (any provider with a mock key)
    if _is_mock():
        is_safe, reason = RemediationGuardrail.validate_command(recommended_action)
        if not is_safe:
            state["confidence_score"] = 15
            state["critique"] = f"[MOCK AUDIT] Command rejected by guardrails: {reason}"
        else:
            state["confidence_score"] = 95
            state["critique"] = (
                "[MOCK AUDIT] Command checked against guardrails and approved."
            )

        # Routing safety rule: low confidence forces manual approval
        if state["confidence_score"] < min_confidence:
            state["status"] = "awaiting_approval"

        state["updated_at"] = _now()
        return state

    system_prompt = """You are OpenSRE Auditor, an expert SRE Auditor.
Audit the proposed remediation action and root cause.
Assign a Confidence Score (integer between 0 and 100) reflecting how safe, relevant, and correct the action is.
Write a brief critique.
Format your output exactly as:

CONFIDENCE SCORE: <score>
CRITIQUE: <one sentence>"""

    user_message = f"""Incident Host: {metric['host']}
Metric: {metric['name']}
Severity: {state['severity']}
Proposed Root Cause: {root_cause}
Proposed Command/Remediation: {recommended_action}
Command OpenSRE will actually execute on approval: {state.get('planned_action') or 'N/A'}"""

    try:
        audit_output = _complete(system_prompt, user_message, max_tokens=256)

        score_match = re.search(
            r"CONFIDENCE\s*SCORE:\s*(\d+)", audit_output, re.IGNORECASE
        )
        crit_match = re.search(r"CRITIQUE:\s*(.*)", audit_output, re.IGNORECASE)

        # An unparseable audit must never be treated as high confidence.
        confidence_score = (
            max(0, min(100, int(score_match.group(1)))) if score_match else 0
        )
        critique = crit_match.group(1).strip() if crit_match else audit_output[:200]

        state["confidence_score"] = confidence_score
        state["critique"] = critique

        # Safety Fallback: low confidence forces manual human verification
        if confidence_score < min_confidence:
            logger.warning(
                "Audit confidence score for incident %s is low (%d): %s",
                state["incident_id"],
                confidence_score,
                critique,
            )
            state["status"] = "awaiting_approval"

    except Exception as e:
        logger.error("Self-critique auditing failed: %s", e)
        state["confidence_score"] = 0
        state["critique"] = "Auditing failed — LLM provider error."
        state["status"] = "awaiting_approval"

    state["updated_at"] = _now()
    return state
