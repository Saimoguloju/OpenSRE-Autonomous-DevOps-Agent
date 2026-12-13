"""Lightweight HTTP server: incident console, JSON API, metrics and health.

Serves on one port (default 127.0.0.1:8000):
  • ``/``           — read-only incident console (auto-refreshing HTML)
  • ``/incidents``  — JSON list of recent incidents (``?limit=N``, max 200)
  • ``/metrics``    — Prometheus exposition (scraped by prometheus.yml)
  • ``/healthz``    — JSON liveness/readiness probe (k8s/docker friendly)

The console is intentionally read-only: approving remediation requires an
authenticated identity, which Slack/Telegram (with approver allowlists) provide.
"""

import html
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from config import config

logger = logging.getLogger(__name__)

_PUBLIC_FIELDS = (
    "incident_id",
    "created_at",
    "updated_at",
    "severity",
    "status",
    "metric",
    "root_cause",
    "root_cause_category",
    "evidence",
    "recommended_action",
    "planned_action",
    "action_taken",
    "confidence_score",
    "critique",
    "human_approved",
    "prompt_version",
    "llm_input_tokens",
    "llm_output_tokens",
)


def _make_handler(store):
    class _Handler(BaseHTTPRequestHandler):
        # Silence the default noisy request logging.
        def log_message(self, *args):  # noqa: D401
            return

        def _send(self, code: int, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - required name
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            if path == "/metrics":
                self._send(200, generate_latest(), CONTENT_TYPE_LATEST)
            elif path in ("/healthz", "/health"):
                self._send(
                    200,
                    json.dumps(health_payload(store)).encode("utf-8"),
                    "application/json",
                )
            elif path == "/incidents":
                limit = _parse_limit(parse_qs(parts.query).get("limit", ["50"])[0])
                body = json.dumps(recent_incidents(store, limit), default=str)
                self._send(200, body.encode("utf-8"), "application/json")
            elif path == "/":
                page = render_console(
                    recent_incidents(store, 50), health_payload(store)
                )
                self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._send(404, b'{"error": "not found"}', "application/json")

    return _Handler


def _parse_limit(raw: str) -> int:
    try:
        return max(1, min(200, int(raw)))
    except ValueError:
        return 50


def recent_incidents(store, limit: int = 50) -> list:
    if store is None:
        return []
    try:
        incidents = store.list_recent(limit=limit)
    except Exception as e:  # pragma: no cover - defensive
        logger.error("Failed to list incidents: %s", e)
        return []
    return [{k: inc.get(k) for k in _PUBLIC_FIELDS} for inc in incidents]


def health_payload(store) -> dict:
    """Build the JSON body for /healthz."""
    active = 0
    if store is not None:
        try:
            active = sum(store.active_count_by_severity().values())
        except Exception:  # pragma: no cover - defensive
            active = -1
    return {
        "status": "ok",
        "simulation_mode": config.simulation_mode,
        "llm_provider": config.llm_provider,
        "model": config.active_model,
        "active_incidents": active,
    }


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


_STATUS_CLASS = {
    "resolved": "ok",
    "ignored": "muted",
    "awaiting_approval": "warn",
    "acting": "info",
}


def render_console(incidents: list, health: dict) -> str:
    """Server-rendered, dependency-free incident console. All values escaped."""
    rows = []
    for inc in incidents:
        m = inc.get("metric") or {}
        evidence = "".join(f"<li>{_e(x)}</li>" for x in (inc.get("evidence") or []))
        tokens = (inc.get("llm_input_tokens") or 0) + (
            inc.get("llm_output_tokens") or 0
        )
        status = inc.get("status") or ""
        rows.append(f"""
<details class="incident">
  <summary>
    <span class="sev sev-{_e(inc.get('severity'))}">{_e(inc.get('severity'))}</span>
    <code>{_e(inc.get('incident_id'))}</code>
    <span class="metric">{_e(m.get('name'))} = {_e(m.get('value'))} {_e(m.get('unit'))}</span>
    <span class="host">{_e(m.get('host'))}</span>
    <span class="status {_STATUS_CLASS.get(status, '')}">{_e(status.replace('_', ' '))}</span>
    <span class="conf">conf {_e(inc.get('confidence_score'))}</span>
  </summary>
  <dl>
    <dt>Created</dt><dd>{_e(inc.get('created_at'))}</dd>
    <dt>Root cause</dt><dd>{_e(inc.get('root_cause'))} <span class="tag">{_e(inc.get('root_cause_category'))}</span></dd>
    <dt>Evidence</dt><dd><ul>{evidence or '<li>—</li>'}</ul></dd>
    <dt>LLM recommendation</dt><dd>{_e(inc.get('recommended_action'))}</dd>
    <dt>Fix It will run</dt><dd><code>{_e(inc.get('planned_action'))}</code></dd>
    <dt>Auditor</dt><dd>{_e(inc.get('critique'))}</dd>
    <dt>Action taken</dt><dd>{_e(inc.get('action_taken') or '—')}</dd>
    <dt>LLM usage</dt><dd>{tokens} tokens · prompt {_e(inc.get('prompt_version'))}</dd>
  </dl>
</details>""")

    body = "".join(rows) or '<p class="empty">No incidents yet.</p>'
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="5">
<title>OpenSRE Console</title>
<style>
:root {{ --bg:#f7f7f5; --fg:#1d1d1b; --card:#fff; --line:#e3e2dd; --muted:#6b6a65;
  --ok:#1f7a4d; --warn:#a15c00; --info:#2457a6; --crit:#b42318; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#141413; --fg:#ecebe6; --card:#1e1e1c;
  --line:#33322f; --muted:#9b9a94; --ok:#4fb980; --warn:#e0a040; --info:#7aa7ef; --crit:#f07066; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg);
  font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif; }}
main {{ max-width:1100px; margin:0 auto; padding:24px 16px; }}
header {{ display:flex; flex-wrap:wrap; gap:12px; align-items:baseline; justify-content:space-between; }}
h1 {{ font-size:20px; margin:0; }}
.meta {{ color:var(--muted); font-size:13px; }}
.incident {{ background:var(--card); border:1px solid var(--line); border-radius:8px; margin:10px 0; }}
summary {{ cursor:pointer; padding:10px 14px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; }}
dl {{ margin:0; padding:4px 14px 14px; display:grid; grid-template-columns:150px 1fr; gap:6px 12px; }}
dt {{ color:var(--muted); }} dd {{ margin:0; overflow-wrap:anywhere; }} ul {{ margin:0; padding-left:18px; }}
code {{ font-family:ui-monospace,Consolas,monospace; font-size:12.5px; }}
.sev {{ font-weight:600; text-transform:uppercase; font-size:11px; }}
.sev-critical {{ color:var(--crit); }} .sev-high {{ color:var(--warn); }}
.status {{ margin-left:auto; font-weight:600; }} .ok {{ color:var(--ok); }} .warn {{ color:var(--warn); }}
.info {{ color:var(--info); }} .muted {{ color:var(--muted); }}
.host, .conf {{ color:var(--muted); }} .tag {{ color:var(--muted); font-size:12px; }}
.empty {{ color:var(--muted); }}
@media (max-width:640px) {{ dl {{ grid-template-columns:1fr; }} .status {{ margin-left:0; }} }}
</style></head>
<body><main>
<header>
  <h1>OpenSRE incident console</h1>
  <span class="meta">{_e(health.get('llm_provider'))} / {_e(health.get('model'))} ·
  {'simulation' if health.get('simulation_mode') else 'LIVE'} ·
  {_e(health.get('active_incidents'))} open · read-only, refreshes every 5s</span>
</header>
{body}
</main></body></html>"""


def start_metrics_server(
    store=None, host: str = "127.0.0.1", port: int = 8000
) -> ThreadingHTTPServer:
    """Start the console/metrics/health server in a daemon thread.

    Binds to localhost by default; set METRICS_HOST=0.0.0.0 (as the Docker
    image does) to expose it to Prometheus on another host/container.
    """
    server = ThreadingHTTPServer((host, port), _make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="metrics")
    thread.start()
    logger.info(
        "Console + metrics server on http://%s:%d (/, /incidents, /metrics, /healthz).",
        host,
        port,
    )
    return server
