import asyncio
import logging
import threading
from typing import Callable, Optional

from agent.state import IncidentState
from config import config
from notifications.approvals import apply_decision, is_authorized

logger = logging.getLogger(__name__)

SEVERITY_EMOJI = {
    "low": ":green_circle:",
    "medium": ":yellow_circle:",
    "high": ":orange_circle:",
    "critical": ":red_circle:",
}

STATUS_TEXT = {
    "resolved": ":white_check_mark: Resolved",
    "ignored": ":no_entry_sign: Ignored",
    "acting": ":gear: Executing fix...",
}


def _build_incident_blocks(incident: IncidentState) -> list:
    metric = incident["metric"]
    emoji = SEVERITY_EMOJI.get(incident["severity"], ":white_circle:")
    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{emoji} OpenSRE Incident — {incident['severity'].upper()}",
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Metric:*\n{metric['name']}"},
                {"type": "mrkdwn", "text": f"*Host:*\n{metric['host']}"},
                {
                    "type": "mrkdwn",
                    "text": f"*Value:*\n{metric['value']} {metric['unit']} (threshold: {metric['threshold']})",
                },
                {
                    "type": "mrkdwn",
                    "text": f"*Incident ID:*\n`{incident['incident_id']}`",
                },
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Root Cause:*\n{incident.get('root_cause') or 'Analyzing...'}",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Recommended Action:*\n`{incident.get('recommended_action') or 'Pending...'}`",
            },
        },
    ]

    if incident.get("planned_action"):
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Fix It will run:*\n`{incident['planned_action']}`",
                },
            }
        )

    status = incident.get("status")
    if status in STATUS_TEXT:
        # Decided / closed: show the outcome instead of the buttons so the
        # decision can't be submitted again from this message.
        text = STATUS_TEXT[status]
        if incident.get("action_taken"):
            text += f"\n{incident['action_taken']}"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
        return blocks

    blocks.append(
        {
            "type": "actions",
            "block_id": f"incident_actions_{incident['incident_id']}",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Fix It"},
                    "style": "primary",
                    "action_id": "approve_action",
                    "value": incident["incident_id"],
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Ignore"},
                    "style": "danger",
                    "action_id": "ignore_action",
                    "value": incident["incident_id"],
                },
            ],
        }
    )
    return blocks


class SlackNotifier:
    """Sends incident alerts to Slack and handles button callbacks."""

    def __init__(self, store=None):
        self.store = store
        self._app = None
        self._client = None
        self._enabled = bool(config.slack_bot_token)
        # Set by the dispatcher so a decision is broadcast to every channel.
        # Called from the Slack listener thread with the resulting incident.
        self.on_decided: Optional[Callable[[IncidentState], None]] = None

        if self._enabled:
            try:
                from slack_bolt.adapter.socket_mode import SocketModeHandler

                self._SocketModeHandler = SocketModeHandler
                self._setup_app()
            except ImportError:
                logger.warning(
                    "slack_bolt not installed — Slack notifications disabled."
                )
                self._enabled = False

    def _setup_app(self):
        from slack_bolt import App

        self._app = App(token=config.slack_bot_token)
        self._client = self._app.client

        @self._app.action("approve_action")
        def handle_approve(ack, body, say):
            ack()
            self._handle_decision("approve", body, say)

        @self._app.action("ignore_action")
        def handle_ignore(ack, body, say):
            ack()
            self._handle_decision("ignore", body, say)

    def _handle_decision(self, action: str, body: dict, say) -> None:
        """Runs in Bolt's worker thread (not the asyncio loop)."""
        incident_id = body["actions"][0]["value"]
        user_id = (body.get("user") or {}).get("id", "")

        if not is_authorized(user_id, config.slack_approver_ids):
            logger.warning(
                "Unauthorized Slack user %s tried to %s incident %s",
                user_id,
                action,
                incident_id,
            )
            say(
                f":lock: <@{user_id}> is not authorized to {action} incident "
                f"`{incident_id}`."
            )
            return

        if self.store is None:
            say(":warning: OpenSRE has no incident store — decision not applied.")
            return

        verb = "approved — executing fix" if action == "approve" else "ignored"
        say(
            f":hourglass_flowing_sand: Incident `{incident_id}` {verb} by <@{user_id}>..."
        )

        result, message = apply_decision(
            self.store, action, incident_id, actor=f"slack:{user_id}"
        )
        if result is None:
            say(f":information_source: {message}")
            return

        say(
            f":white_check_mark: {message}"
            if result["status"] == "resolved"
            else message
        )
        if self.on_decided:
            self.on_decided(result)  # broadcasts to all channels incl. this one
        else:
            self._update_message(result)

    def _apply_decision(self, action: str, incident_id: str) -> Optional[IncidentState]:
        """Apply a decision without Slack I/O (useful for tests)."""
        return apply_decision(self.store, action, incident_id, actor="slack")[0]

    # ── Sync Slack Web API calls (run in a worker thread from async code) ────

    def _post_message(self, incident: IncidentState) -> Optional[str]:
        resp = self._client.chat_postMessage(
            channel=config.slack_alert_channel,
            blocks=_build_incident_blocks(incident),
            text=f"Incident {incident['incident_id']}: {incident['metric']['name']} alert",
        )
        return resp["ts"]

    def _update_message(self, incident: IncidentState) -> None:
        if not incident.get("slack_message_ts"):
            return
        status_text = STATUS_TEXT.get(
            incident["status"], f"Status: {incident['status']}"
        )
        try:
            self._client.chat_update(
                channel=config.slack_alert_channel,
                ts=incident["slack_message_ts"],
                text=f"Incident {incident['incident_id']} — {status_text}",
                blocks=_build_incident_blocks(incident),
            )
        except Exception as e:
            logger.error("Slack send_update failed: %s", e)

    async def send_alert(self, incident: IncidentState) -> Optional[str]:
        """Post incident card to Slack. Returns message timestamp."""
        if not self._enabled:
            self._log_to_console(incident)
            return None

        try:
            return await asyncio.to_thread(self._post_message, incident)
        except Exception as e:
            logger.error("Slack send_alert failed: %s", e)
            return None

    async def send_update(self, incident: IncidentState):
        """Update an existing Slack message with resolution status."""
        if not self._enabled or not incident.get("slack_message_ts"):
            return
        await asyncio.to_thread(self._update_message, incident)

    def start_socket_mode(self):
        if not self._enabled or not config.slack_app_token:
            logger.info("Slack socket mode not started (token missing or disabled).")
            return
        handler = self._SocketModeHandler(self._app, config.slack_app_token)
        thread = threading.Thread(target=handler.start, daemon=True, name="slack")
        thread.start()
        logger.info("Slack socket mode started.")

    def _log_to_console(self, incident: IncidentState):
        """Fallback when Slack is not configured."""
        metric = incident["metric"]
        print("\n" + "=" * 60)
        print(
            f"  OPENSRE ALERT [{incident['severity'].upper()}] — {incident['incident_id']}"
        )
        print("=" * 60)
        print(f"  Metric   : {metric['name']} = {metric['value']} {metric['unit']}")
        print(f"  Host     : {metric['host']}")
        print(f"  Status   : {incident['status']}")
        print(f"  Cause    : {incident.get('root_cause') or 'Analyzing...'}")
        print(f"  Advice   : {incident.get('recommended_action') or 'Pending...'}")
        if incident.get("planned_action"):
            print(f"  On fix   : {incident['planned_action']}")
        if incident.get("action_taken"):
            print(f"  Taken    : {incident['action_taken']}")
        print("=" * 60 + "\n")
