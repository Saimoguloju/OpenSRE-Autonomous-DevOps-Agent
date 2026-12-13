"""
OpenSRE — Telegram Notifier (with interactive approval)

Sends incident alerts to a Telegram chat and — when a store is provided — attaches
inline Approve / Ignore buttons. Button presses are handled by a background
long-poller that resumes the LangGraph pipeline, mirroring the Slack flow.

Messages use Telegram's HTML parse mode with every dynamic value escaped.
(Legacy Markdown rejects the whole message on any unmatched "_" or "*" — e.g. a
metric named "cpu_usage" — so alerts silently failed to send.)

Setup:
  1. Message @BotFather on Telegram → /newbot → copy the token
  2. Add the bot to your group/channel and make it an admin
  3. Get your chat_id: https://api.telegram.org/bot<TOKEN>/getUpdates
  4. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in your .env
  5. (Recommended) set TELEGRAM_APPROVER_IDS to the user IDs allowed to approve
"""

import asyncio
import html
import logging
import threading
from typing import Callable, Optional

from agent.state import IncidentState
from config import config
from notifications.approvals import apply_decision, is_authorized

logger = logging.getLogger(__name__)

# callback_data format: "opensre:<action>:<incident_id>" (well under Telegram's 64B cap)
_CB_PREFIX = "opensre"
_PARSE_MODE = "HTML"
_MAX_MESSAGE_LEN = 4096

SEVERITY_EMOJI = {
    "low": "🟢",
    "medium": "🟡",
    "high": "🟠",
    "critical": "🔴",
}

STATUS_EMOJI = {
    "resolved": "✅",
    "ignored": "🚫",
    "acting": "⚙️",
    "awaiting_approval": "⏳",
    "detected": "🔍",
    "analyzing": "🧠",
}


def _e(value) -> str:
    """HTML-escape any value for Telegram's HTML parse mode."""
    return html.escape(str(value), quote=False)


def _truncate(text: str) -> str:
    if len(text) <= _MAX_MESSAGE_LEN:
        return text
    return text[: _MAX_MESSAGE_LEN - 1] + "…"


def _build_alert_message(incident: IncidentState) -> str:
    """Build an HTML-formatted alert message for Telegram."""
    metric = incident["metric"]
    emoji = SEVERITY_EMOJI.get(incident["severity"], "⚪")
    status_emoji = STATUS_EMOJI.get(incident["status"], "")
    root_cause = incident.get("root_cause")
    recommended = incident.get("recommended_action")

    lines = [
        f"{emoji} <b>OpenSRE Incident — {_e(incident['severity'].upper())}</b>",
        "",
        f"📋 <b>ID:</b> <code>{_e(incident['incident_id'])}</code>",
        f"📊 <b>Metric:</b> {_e(metric['name'])}",
        f"🖥️ <b>Host:</b> <code>{_e(metric['host'])}</code>",
        f"📈 <b>Value:</b> {_e(metric['value'])} {_e(metric['unit'])} "
        f"<i>(threshold: {_e(metric['threshold'])})</i>",
        f"{status_emoji} <b>Status:</b> {_e(incident['status'].replace('_', ' ').title())}",
        "",
        "🔎 <b>Root Cause:</b>",
        _e(root_cause) if root_cause else "<i>Analyzing...</i>",
        "",
        "🛠️ <b>Recommended Action:</b>",
        f"<code>{_e(recommended or 'Pending...')}</code>",
    ]

    if incident.get("planned_action"):
        lines += [
            "",
            "▶️ <b>Fix It will run:</b>",
            f"<code>{_e(incident['planned_action'])}</code>",
        ]

    if incident.get("action_taken"):
        lines += ["", "✅ <b>Action Taken:</b>", _e(incident["action_taken"])]

    return _truncate("\n".join(lines))


def _build_resolution_message(incident: IncidentState) -> str:
    """Short resolution / update message."""
    emoji = STATUS_EMOJI.get(incident["status"], "🚫")
    return _truncate(
        f"{emoji} <b>Incident <code>{_e(incident['incident_id'])}</code> — "
        f"{_e(incident['status'].replace('_', ' ').title())}</b>\n"
        f"Action: {_e(incident.get('action_taken') or 'N/A')}"
    )


def _parse_callback_data(data: str) -> Optional[tuple]:
    """Parse "opensre:<action>:<incident_id>" -> (action, incident_id) or None."""
    parts = (data or "").split(":", 2)
    if len(parts) == 3 and parts[0] == _CB_PREFIX and parts[1] in ("approve", "ignore"):
        return parts[1], parts[2]
    return None


class TelegramNotifier:
    """Sends incident alerts to a Telegram chat using python-telegram-bot v20+.

    When constructed with a ``store``, alerts carry inline Approve / Ignore
    buttons and a background poller resumes the pipeline on a button press.
    """

    def __init__(self, store=None):
        self._bot = None
        self.store = store
        self._enabled = bool(config.telegram_bot_token and config.telegram_chat_id)
        # Set by the dispatcher so a decision is broadcast to every channel.
        # Called from the Telegram poller thread with the resulting incident.
        self.on_decided: Optional[Callable[[IncidentState], None]] = None

        if self._enabled:
            try:
                from telegram import Bot

                self._bot = Bot(token=config.telegram_bot_token)
                logger.info(
                    "Telegram notifier enabled → chat_id=%s", config.telegram_chat_id
                )
            except ImportError:
                logger.warning(
                    "python-telegram-bot not installed — Telegram notifications disabled. "
                    "Run: pip install python-telegram-bot"
                )
                self._enabled = False

    def _keyboard(self, incident: IncidentState):
        """Inline Approve / Ignore keyboard — only while a decision is pending."""
        if not self.store or incident.get("status") != "awaiting_approval":
            return None
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        incident_id = incident["incident_id"]
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ Fix It", callback_data=f"{_CB_PREFIX}:approve:{incident_id}"
                    ),
                    InlineKeyboardButton(
                        "🚫 Ignore", callback_data=f"{_CB_PREFIX}:ignore:{incident_id}"
                    ),
                ]
            ]
        )

    def _apply_decision(
        self, action: str, incident_id: str, actor: str = "telegram"
    ) -> Optional[IncidentState]:
        """Apply a human decision and resume the pipeline. Returns the result state.

        Pure of any Telegram I/O so it can be unit-tested directly. Returns None
        when nothing was executed (e.g. the incident was already decided).
        """
        return apply_decision(self.store, action, incident_id, actor=actor)[0]

    async def send_alert(self, incident: IncidentState) -> bool:
        """Send an incident alert (with approval buttons if interactive)."""
        if not self._enabled:
            return False

        try:
            await self._bot.send_message(
                chat_id=config.telegram_chat_id,
                text=_build_alert_message(incident),
                parse_mode=_PARSE_MODE,
                reply_markup=self._keyboard(incident),
            )
            logger.info("Telegram alert sent for incident %s", incident["incident_id"])
            return True
        except Exception as e:
            logger.error("Telegram send_alert failed: %s", e)
            return False

    async def _on_callback(self, update, context):
        """Handle an inline-button press: resume the incident and report back."""
        query = update.callback_query
        parsed = _parse_callback_data(query.data)
        if parsed is None:
            await query.answer()
            return
        action, incident_id = parsed

        # Only accept presses from the configured alert chat...
        chat = getattr(query.message, "chat", None)
        if chat is None or str(chat.id) != str(config.telegram_chat_id):
            logger.warning(
                "Ignoring Telegram callback from unexpected chat %s",
                getattr(chat, "id", None),
            )
            await query.answer("This chat is not configured for OpenSRE.")
            return

        # ...and only from authorized approvers.
        user_id = query.from_user.id if query.from_user else ""
        if not is_authorized(user_id, config.telegram_approver_ids):
            logger.warning(
                "Unauthorized Telegram user %s tried to %s incident %s",
                user_id,
                action,
                incident_id,
            )
            await query.answer("You are not authorized to approve OpenSRE actions.")
            return

        await query.answer()
        logger.info("Telegram user %s: %s incident %s", user_id, action, incident_id)

        # Remove the buttons right away so the decision can't be double-submitted.
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception as e:  # pragma: no cover - best-effort UI cleanup
            logger.debug("Could not clear Telegram keyboard: %s", e)

        # Remediation + post-mortem may block (kubectl, LLM) — keep the poller responsive.
        result, message = await asyncio.to_thread(
            apply_decision, self.store, action, incident_id, f"telegram:{user_id}"
        )

        if result is not None and self.on_decided:
            self.on_decided(result)  # dispatcher broadcasts to every channel
            return

        text = _build_resolution_message(result) if result else _e(message)
        try:
            await context.bot.send_message(
                chat_id=config.telegram_chat_id, text=text, parse_mode=_PARSE_MODE
            )
        except Exception as e:  # pragma: no cover - best-effort
            logger.error("Telegram resolution message failed: %s", e)

    def start_polling(self):
        """Start the inline-button listener in a daemon thread (no-op if disabled)."""
        if not self._enabled or not self.store:
            logger.info(
                "Telegram interactive approval not started (disabled or no store)."
            )
            return

        def _run():
            try:
                from telegram.ext import Application, CallbackQueryHandler

                asyncio.set_event_loop(asyncio.new_event_loop())
                app = Application.builder().token(config.telegram_bot_token).build()
                app.add_handler(
                    CallbackQueryHandler(self._on_callback, pattern=f"^{_CB_PREFIX}:")
                )
                # stop_signals=None: signal handlers only work on the main thread.
                app.run_polling(stop_signals=None, close_loop=False)
            except Exception as e:  # pragma: no cover - runtime/network dependent
                logger.error("Telegram poller stopped: %s", e)

        threading.Thread(target=_run, daemon=True, name="telegram-poller").start()
        logger.info("Telegram interactive approval started (polling).")

    async def send_update(self, incident: IncidentState) -> bool:
        """Send a resolution/status update message."""
        if not self._enabled:
            return False

        try:
            await self._bot.send_message(
                chat_id=config.telegram_chat_id,
                text=_build_resolution_message(incident),
                parse_mode=_PARSE_MODE,
            )
            logger.info("Telegram update sent for incident %s", incident["incident_id"])
            return True
        except Exception as e:
            logger.error("Telegram send_update failed: %s", e)
            return False
