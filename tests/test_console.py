"""Tests for the incident console / JSON API and scenario replay."""

import asyncio
import json
import urllib.request

from agent.state import new_incident
from observability import recent_incidents, render_console, start_metrics_server


def _incident(mock_metric, **overrides):
    inc = new_incident(mock_metric, "high")
    inc["status"] = "awaiting_approval"
    inc.update(overrides)
    return inc


def test_console_escapes_untrusted_content(mock_metric):
    inc = _incident(
        mock_metric,
        root_cause="<script>alert('x')</script>",
        evidence=["<img src=x onerror=alert(1)>"],
    )
    page = render_console([inc], {"llm_provider": "anthropic", "model": "m"})
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page
    assert "<img src=x" not in page


def test_recent_incidents_exposes_public_fields_only(temp_db, mock_metric):
    temp_db.save(_incident(mock_metric, planned_action="kubectl delete pod p -n x"))
    data = recent_incidents(temp_db, 10)
    assert data[0]["planned_action"] == "kubectl delete pod p -n x"
    assert "slack_message_ts" not in data[0]
    assert "diagnostics" not in data[0]


def test_http_endpoints_serve_console_json_and_health(temp_db, mock_metric):
    temp_db.save(_incident(mock_metric))
    server = start_metrics_server(store=temp_db, host="127.0.0.1", port=0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/incidents?limit=5") as r:
            assert len(json.loads(r.read())) == 1
        with urllib.request.urlopen(base + "/") as r:
            assert b"OpenSRE incident console" in r.read()
        with urllib.request.urlopen(base + "/healthz") as r:
            assert json.loads(r.read())["active_incidents"] == 1
    finally:
        server.shutdown()


def test_scenario_replay_creates_incident(temp_db, monkeypatch, tmp_path):
    import main
    from evals.harness import build_incident, load_scenarios

    monkeypatch.chdir(tmp_path)
    scenario = load_scenarios(ids=["k8s-missing-env-var"])[0]
    sent = []

    class FakeDispatcher:
        async def send_alert(self, incident):
            sent.append(incident)

        async def send_update(self, incident):
            pass

    asyncio.run(
        main.process_incident(build_incident(scenario), temp_db, FakeDispatcher())
    )
    stored = temp_db.list_recent(5)
    assert len(stored) == 1
    assert stored[0]["planned_action"].startswith("kubectl delete pod payments-worker")
    assert sent and sent[0]["status"] == "awaiting_approval"  # critical -> human
