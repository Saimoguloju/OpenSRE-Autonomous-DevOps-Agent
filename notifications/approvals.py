"""
Shared human-approval logic for interactive channels (Slack, Telegram).

Every Fix It / Ignore press goes through :func:`apply_decision`, which:
  1. atomically claims the incident (only an ``awaiting_approval`` incident can
     be decided, so double clicks or approving on two channels run the fix at
     most once), then
  2. resumes the pipeline (execute or mark ignored) and persists the result.

Authorization (who may press the buttons) is checked by the channel via
:func:`is_authorized`, since only the channel knows the presser's identity.
"""

import logging
from typing import Iterable, Optional, Tuple

from agent.state import IncidentState

logger = logging.getLogger(__name__)

VALID_ACTIONS = ("approve", "ignore")


def is_authorized(user_id, allowed: Iterable[str]) -> bool:
    """True if ``user_id`` may decide. An empty allowlist permits everyone."""
    allowed = list(allowed)
    if not allowed:
        return True
    return str(user_id) in allowed


def apply_decision(
    store, action: str, incident_id: str, actor: str = "unknown"
) -> Tuple[Optional[IncidentState], str]:
    """Apply a human decision. Returns ``(result_state_or_None, message)``.

    ``result`` is None when nothing was executed (no store, unknown action,
    unknown incident, or a decision was already applied).
    """
    if store is None:
        return None, "No incident store configured — decision not applied."
    if action not in VALID_ACTIONS:
        return None, f"Unknown action '{action}'."

    approved = action == "approve"
    if not store.claim_decision(incident_id, approved):
        current = store.get(incident_id)
        if current is None:
            return None, f"Incident {incident_id} not found."
        status = current["status"].replace("_", " ")
        logger.info(
            "Decision '%s' by %s for incident %s ignored — already %s.",
            action,
            actor,
            incident_id,
            status,
        )
        return None, f"Incident {incident_id} is already {status} — no action taken."

    logger.info("Incident %s: %s by %s", incident_id, action, actor)
    incident = store.get(incident_id)
    if incident is None:  # pragma: no cover - deleted between claim and read
        return None, f"Incident {incident_id} not found."

    from agent.graph import resume_incident

    result = resume_incident(incident)
    store.save(result)

    if result["status"] == "resolved":
        message = f"Incident {incident_id} resolved: {result.get('action_taken')}"
    elif approved and result["status"] == "awaiting_approval":
        message = (
            f"Remediation for incident {incident_id} FAILED: "
            f"{result.get('action_taken')} — approve again to retry."
        )
    else:
        message = (
            f"Incident {incident_id} {result['status']}: {result.get('action_taken')}"
        )
    return result, message
