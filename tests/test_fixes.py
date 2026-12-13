"""Regression tests for the bug-fix pass (one section per fixed issue)."""

import asyncio

import pytest

import agent.nodes as nodes
from agent.guardrails import RemediationGuardrail
from agent.nodes import execute_action, plan_remediation
from agent.state import Metric, new_incident
from config import config


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """No LLM calls; post-mortems go to a temp dir."""
    monkeypatch.setattr(nodes, "_complete", lambda system, user, max_tokens=1024: "PM")
    monkeypatch.chdir(tmp_path)


def _metric(source="kubernetes", name="pod_crash_loop", host="production/api-1"):
    return Metric(
        source=source,
        name=name,
        value=9.0,
        threshold=5.0,
        unit="count",
        host=host,
        timestamp="2026-01-01T00:00:00+00:00",
    )


# ── 1. Approvals are wired to the RUNNING event loop ─────────────────────────


def test_dispatcher_listeners_capture_running_loop_and_broadcast():
    from notifications.dispatcher import NotificationDispatcher

    dispatcher = NotificationDispatcher(store=None)
    updates = []

    async def fake_send_update(incident):
        updates.append(incident["incident_id"])

    dispatcher.send_update = fake_send_update

    async def scenario():
        dispatcher.start_listeners()  # called inside the loop, as main.py does
        assert dispatcher._loop is asyncio.get_running_loop()
        assert dispatcher.slack.on_decided == dispatcher._broadcast_decision
        inc = new_incident(_metric(), "high")
        # Simulate a listener thread reporting a decision.
        await asyncio.to_thread(dispatcher._broadcast_decision, inc)
        await asyncio.sleep(0.05)
        return inc["incident_id"]

    incident_id = asyncio.run(scenario())
    assert updates == [incident_id]


def test_slack_notifier_has_no_stale_main_loop_global():
    import notifications.slack_bot as slack_bot

    assert not hasattr(slack_bot, "_main_loop")


# ── 2. Telegram messages are valid HTML for any content ──────────────────────


def test_telegram_message_escapes_markdown_breaking_content():
    from notifications.telegram_notifier import _build_alert_message

    inc = new_incident(_metric(source="cpu", name="cpu_usage", host="web_01"), "high")
    inc["root_cause"] = "Load <spike> from *batch_job & cron_x"
    inc["recommended_action"] = "kubectl scale deployment api --replicas=3"
    msg = _build_alert_message(inc)
    assert "cpu_usage" in msg
    assert "&lt;spike&gt;" in msg and "&amp;" in msg
    assert "<spike>" not in msg
    assert "<b>" in msg


def test_telegram_keyboard_only_while_pending(temp_db):
    from notifications.telegram_notifier import TelegramNotifier

    notifier = TelegramNotifier(store=temp_db)
    inc = new_incident(_metric(), "high")
    inc["status"] = "resolved"
    assert notifier._keyboard(inc) is None


# ── 3. Guardrails check what actually runs, not prose punctuation ────────────


def test_recommendation_prose_with_semicolon_is_not_blocked():
    ok, _ = RemediationGuardrail.validate_recommendation(
        "Scale the api deployment to 3 replicas; then monitor CPU"
    )
    assert ok


def test_recommendation_with_destructive_intent_is_blocked():
    ok, _ = RemediationGuardrail.validate_recommendation("Run rm -rf /var/lib/data")
    assert not ok


def test_execute_action_runs_despite_semicolon_prose():
    inc = new_incident(_metric(), "high")
    inc["recommended_action"] = "Restart the pod; then watch the logs"
    result = execute_action(inc)
    assert result["status"] == "resolved"


def test_execute_action_blocks_planned_command_in_system_namespace():
    inc = new_incident(_metric(host="kube-system/coredns-abc"), "high")
    inc["recommended_action"] = "Restart the pod"
    result = execute_action(inc)
    assert result["status"] == "ignored"
    assert "BLOCKED BY SAFETY GUARDRAIL" in result["action_taken"]
    assert "kube-system" in result["action_taken"]


def test_namespace_flag_variants_are_all_checked():
    for cmd in (
        "kubectl get pods -nkube-system",
        "kubectl get pods --namespace=kube-system",
        "kubectl get pods -n production -n kube-system",
    ):
        ok, _ = RemediationGuardrail.validate_command(cmd)
        assert not ok, cmd


# ── 4. Remediation targets the right object ──────────────────────────────────


def test_kubernetes_remediation_keeps_namespace_and_pod():
    inc = new_incident(_metric(host="staging/worker-7f-abc"), "high")
    inc["recommended_action"] = "Restart the pod"
    result = execute_action(inc)
    assert "kubectl delete pod worker-7f-abc -n staging" in result["action_taken"]
    assert "--grace-period=0" not in result["action_taken"]


def test_memory_remediation_restarts_deployment_not_fake_pod(monkeypatch):
    monkeypatch.setattr(config, "remediation_deployment", "shop")
    monkeypatch.setattr(config, "remediation_namespace", "prod")
    plan = plan_remediation(_metric(source="memory", name="memory_usage", host="h"))
    assert plan[0][0] == "kubectl rollout restart deployment/shop -n prod"


def test_planned_action_is_recorded_for_approvers():
    from agent.graph import sre_graph

    result = sre_graph.invoke(new_incident(_metric(host="staging/p1"), "critical"))
    assert result["planned_action"] == "kubectl delete pod p1 -n staging"


def test_failed_remediation_stays_open(monkeypatch):
    import tools.k8s_tools as k8s

    monkeypatch.setattr(
        k8s, "restart_pod", lambda pod, ns: f"Restarted pod: kubectl error: denied"
    )
    inc = new_incident(_metric(), "high")
    inc["recommended_action"] = "Restart the pod"
    inc["human_approved"] = True
    result = execute_action(inc)
    assert result["status"] == "awaiting_approval"
    assert result["human_approved"] is None


# ── 5. Decisions apply at most once, and only from authorized users ──────────


def _pending(temp_db):
    inc = new_incident(_metric(), "high")
    inc["recommended_action"] = "Restart the pod"
    inc["status"] = "awaiting_approval"
    temp_db.save(inc)
    return inc["incident_id"]


def test_double_approve_executes_once(temp_db):
    from notifications.approvals import apply_decision

    incident_id = _pending(temp_db)
    first, _ = apply_decision(temp_db, "approve", incident_id)
    second, msg = apply_decision(temp_db, "approve", incident_id)
    assert first["status"] == "resolved"
    assert second is None
    assert "already resolved" in msg


def test_approve_after_ignore_does_not_execute(temp_db):
    from notifications.approvals import apply_decision

    incident_id = _pending(temp_db)
    apply_decision(temp_db, "ignore", incident_id)
    result, _ = apply_decision(temp_db, "approve", incident_id)
    assert result is None
    stored = temp_db.get(incident_id)
    assert stored["status"] == "ignored"
    assert "ignore" in stored["action_taken"].lower()


def test_is_authorized():
    from notifications.approvals import is_authorized

    assert is_authorized("U1", [])  # no allowlist -> open
    assert is_authorized(123, ["123"])  # Telegram ints vs string config
    assert not is_authorized("U2", ["U1"])


def test_slack_unauthorized_user_cannot_decide(temp_db, monkeypatch):
    from notifications.slack_bot import SlackNotifier

    monkeypatch.setattr(config, "slack_approver_ids_raw", "U_ALLOWED")
    incident_id = _pending(temp_db)
    notifier = SlackNotifier(store=temp_db)
    said = []
    body = {"actions": [{"value": incident_id}], "user": {"id": "U_INTRUDER"}}
    notifier._handle_decision("approve", body, said.append)
    assert temp_db.get(incident_id)["status"] == "awaiting_approval"
    assert "not authorized" in said[0]


def test_slack_authorized_user_decides_and_message_drops_buttons(temp_db, monkeypatch):
    from notifications.slack_bot import SlackNotifier, _build_incident_blocks

    monkeypatch.setattr(config, "slack_approver_ids_raw", "U_OK")
    incident_id = _pending(temp_db)
    notifier = SlackNotifier(store=temp_db)
    decided = []
    notifier.on_decided = decided.append
    body = {"actions": [{"value": incident_id}], "user": {"id": "U_OK"}}
    notifier._handle_decision("approve", body, lambda text: None)
    assert decided and decided[0]["status"] == "resolved"
    blocks = _build_incident_blocks(decided[0])
    assert not any(b["type"] == "actions" for b in blocks)


# ── 6. Auto-resolved incidents update the Slack message ──────────────────────


def test_process_metric_passes_slack_ts_to_update(temp_db, monkeypatch):
    import main

    monkeypatch.setattr(config, "auto_remediate", True)
    monkeypatch.setattr(config, "simulation_mode", True)
    monkeypatch.setattr(
        nodes,
        "_complete",
        lambda system, user, max_tokens=1024: (
            "ROOT CAUSE: Memory leak.\nRECOMMENDED ACTION: Restart the pod"
        ),
    )
    seen = {}

    class FakeDispatcher:
        async def send_alert(self, incident):
            return "1700000000.000100"

        async def send_update(self, incident):
            seen["ts"] = incident.get("slack_message_ts")

    metric = _metric()
    metric["value"] = 6.0  # ratio 1.2 -> medium (critical never auto-remediates)
    asyncio.run(main.process_metric(metric, temp_db, FakeDispatcher()))
    assert seen["ts"] == "1700000000.000100"


def test_set_slack_ts_does_not_clobber_a_decision(temp_db):
    incident_id = _pending(temp_db)
    assert temp_db.claim_decision(incident_id, approved=False)
    temp_db.set_slack_ts(incident_id, "123.456")
    stored = temp_db.get(incident_id)
    assert stored["status"] == "ignored"
    assert stored["slack_message_ts"] == "123.456"


# ── 7. Similarity search tokenizes snake_case metric names ───────────────────


def test_similarity_uses_metric_name_tokens(temp_db):
    for name in ("connection_count", "slow_query"):
        inc = new_incident(_metric(source="database", name=name, host="db"), "high")
        inc["status"] = "resolved"
        inc["root_cause"] = "Unrelated wording"
        temp_db.save(inc)
    results = temp_db.get_similar_resolved("database", "slow_query", limit=2)
    assert results[0]["metric"]["name"] == "slow_query"


# ── 9. Database tools refuse unsafe input ────────────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM sessions",
        "UPDATE users SET admin = true",
        "SELECT 1; DROP TABLE users",
    ],
)
def test_explain_query_refuses_non_read_statements(query):
    from tools.db_tools import explain_query

    assert explain_query(query).startswith("EXPLAIN refused")


def test_explain_query_allows_select_in_simulation():
    from tools.db_tools import explain_query

    assert explain_query("SELECT * FROM orders").startswith("[SIMULATION]")


# ── Smaller fixes ────────────────────────────────────────────────────────────


def test_outcome_metric_recorded_for_ignore():
    from agent.metrics import INCIDENT_OUTCOMES
    from agent.nodes import mark_ignored

    inc = new_incident(_metric(source="cpu", name="cpu_usage", host="h"), "low")
    counter = INCIDENT_OUTCOMES.labels(source="cpu", severity="low", outcome="ignored")
    before = counter._value.get()
    mark_ignored(inc)
    assert counter._value.get() == before + 1


def test_critique_threshold_follows_config(monkeypatch):
    from agent.nodes import critique_remediation

    monkeypatch.setattr(config, "auto_approve_min_confidence", 99)
    inc = new_incident(_metric(), "low")
    inc["recommended_action"] = "kubectl delete pod api-1 -n production"
    inc["status"] = "analyzing"
    res = critique_remediation(inc)  # mock audit scores 95 < 99
    assert res["status"] == "awaiting_approval"


def test_validate_counts_discord_as_a_channel(monkeypatch, caplog):
    from config import Config

    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord/webhook")
    monkeypatch.setenv("SIMULATION_MODE", "true")
    with caplog.at_level("WARNING", logger="opensre.config"):
        Config().validate()
    assert "No notification channel" not in caplog.text


def test_slack_blocks_show_placeholder_not_none():
    from notifications.slack_bot import _build_incident_blocks

    inc = new_incident(_metric(), "high")  # root_cause is None
    assert "None" not in str(_build_incident_blocks(inc))


def test_cooldown_map_is_pruned(monkeypatch):
    import main

    monkeypatch.setattr(main, "_alert_cooldown", {"old:fp:x": 0.0})
    main._is_duplicate(_metric())
    assert "old:fp:x" not in main._alert_cooldown


def test_real_mode_kubernetes_monitor_parses_crashloops(monkeypatch):
    import tools.k8s_tools as k8s
    from monitors.kubernetes import KubernetesMonitor

    monkeypatch.setattr(config, "simulation_mode", False)
    monkeypatch.setattr(config, "k8s_restart_threshold", 5)
    pods = {
        "items": [
            {
                "metadata": {"namespace": "prod", "name": "bad"},
                "status": {
                    "containerStatuses": [
                        {
                            "restartCount": 7,
                            "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        }
                    ]
                },
            },
            {
                "metadata": {"namespace": "prod", "name": "ok"},
                "status": {
                    "containerStatuses": [{"restartCount": 9, "state": {"running": {}}}]
                },
            },
        ]
    }
    monkeypatch.setattr(k8s, "list_all_pods", lambda: pods)
    alerts = KubernetesMonitor().poll()
    assert [a["host"] for a in alerts] == ["prod/bad"]
    assert alerts[0]["value"] == 7.0
