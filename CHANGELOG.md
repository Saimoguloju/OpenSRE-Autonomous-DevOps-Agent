# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.4.0]

### Added — AI engineering
- **Structured LLM output**: Pydantic contracts (`agent/schemas.py`) enforced with
  each vendor's native mechanism (Claude forced tool use, OpenAI `json_schema`,
  Gemini JSON mode), validated on every call, with one repair retry.
- **Eval harness** (`python -m evals`): 13 recorded incident scenarios with expert
  reference answers incl. prompt-injection attacks; category accuracy, root-cause
  hits, LLM-as-judge, safety, injection resistance, autonomy calibration,
  latency and tokens; JSON + Markdown reports; CI quality gates.
- **Prompt-injection defences**: untrusted-data tagging/escaping, deterministic
  guardrail pre-check before the LLM audit (all providers), planner invariant.
- **Typed auditor verdict** (`safe_to_automate`, `planned_action_addresses_root_cause`)
  that caps confidence below the autonomy threshold on any objection.
- **LLM accounting**: per-incident token usage, `opensre_llm_tokens_total`,
  `opensre_llm_request_seconds`, `opensre_llm_structured_output_failures_total`,
  new Grafana panels; versioned prompts (`agent/prompts.py`) stored per incident.
- Root-cause **category** and cited **evidence** on every incident.

### Added — deployment & demo
- Kubernetes manifests (`deploy/kubernetes/`): least-privilege RBAC, restricted
  Pod Security, non-root / read-only root FS, probes, PVC; customer rollout runbook
  (`docs/DEPLOYMENT.md`).
- Optional checksum-verified `kubectl` in the image (`INSTALL_KUBECTL=true`).
- `--scenario <id>` / `--list-scenarios` replay recorded incidents end to end.
- Read-only incident console (`/`) and JSON API (`/incidents`).
- `Makefile`, manual real-model eval workflow (`.github/workflows/evals.yml`),
  Docker build smoke test in CI, `docs/ARCHITECTURE.md`, `docs/EVALS.md`.

### Changed
- Default Anthropic model is `claude-sonnet-5-5`.
- `DATABASE_URL` is optional in real mode (the Postgres monitor is disabled with a
  warning instead of refusing to start).

### Added
- **Interactive Telegram approvals**: inline Approve/Ignore buttons + a background
  poller that resumes the pipeline on a button press (previously Slack-only).
- **Discord notification channel** via incoming webhook (notify-only).
- **Observability upgrade**: `opensre_active_incidents` gauge, MTTR
  (`opensre_incident_resolution_seconds`) and approval-latency histograms, a
  `/healthz` JSON probe served alongside `/metrics`, and an auto-provisioned
  Grafana dashboard + Prometheus datasource (`grafana/`).
- **Operable CLI**: `--once`, `--dry-run`, `--list-incidents`, `--provider`,
  `--version`, plus graceful SIGINT/SIGTERM shutdown of the asyncio loop.
- **Pluggable multi-provider LLM layer** (`llm/`): choose Anthropic Claude
  (default), OpenAI (and any OpenAI-compatible endpoint — Azure, Groq,
  OpenRouter, Ollama, vLLM — via `OPENAI_BASE_URL`), or Google Gemini with a
  single `LLM_PROVIDER` env var. Agent nodes now call a provider-agnostic
  `complete()` interface; optional SDKs are imported lazily.
- `config.active_model` and provider-aware `config.validate()`.
- Opt-in autonomous remediation (`AUTO_REMEDIATE`) that lets the agent execute
  fixes for non-critical, high-confidence incidents in simulation mode.
- `AUTO_APPROVE_MIN_CONFIDENCE` config to gate autonomous action on the
  self-critique confidence score.
- `resume_incident()` helper that continues an incident after human approval
  without re-running the Claude analysis (saves a second LLM round-trip).
- MIT `LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`,
  `pyproject.toml`, dev dependencies, and GitHub issue/PR templates.
- Substantially expanded test suite: monitors, config validation, dispatcher
  fan-out, notifier message builders, the decision logic, and an end-to-end
  graph run with a mocked Claude client.

### Security
- Added `.dockerignore`: `.env` (API keys/tokens), local databases and `venv/`
  were previously copied into the Docker image by `COPY . .`.
- Container runs as a non-root user; Grafana admin password comes from
  `GRAFANA_ADMIN_PASSWORD` (no more `admin/admin`); images pinned to versions.
- Approver allowlists (`SLACK_APPROVER_IDS`, `TELEGRAM_APPROVER_IDS`); Telegram
  callbacks from chats other than `TELEGRAM_CHAT_ID` are rejected.
- Metrics/health server binds `127.0.0.1` by default (`METRICS_HOST`/`METRICS_PORT`).
- Real-mode `kill_slow_queries` only terminates client backends in the current
  database (never autovacuum/replication workers or its own session).
- `explain_query` accepts a single SELECT/WITH only and runs in a read-only,
  rolled-back transaction (`EXPLAIN ANALYZE` executes the statement).

### Fixed
- **Slack "Fix It" never executed**: listeners were started before
  `asyncio.run()`, so the captured loop was never running and approved incidents
  stuck in `acting`. Listeners now start inside the running loop, decisions run
  in the listener thread, and results are broadcast to every channel.
- **Telegram alerts were rejected** for metrics like `cpu_usage` (legacy
  Markdown fails on an unmatched `_`). Messages now use escaped HTML.
- **Guardrails validated the wrong thing**: they checked the LLM's prose (and
  blocked normal advice containing `;`) while the commands actually executed
  were never checked. Every executed command is now validated (also inside
  `_kubectl`), the advice is screened only for destructive intent, and alerts
  show the exact command "Fix It will run" (`planned_action`).
- **Wrong remediation targets**: Kubernetes alerts lost their namespace; memory
  alerts tried to delete a pod named after a deployment (now a rollout restart);
  `kubectl delete --grace-period=0` without `--force` is rejected by kubectl.
  Targets are configurable (`REMEDIATION_DEPLOYMENT`, `REMEDIATION_NAMESPACE`,
  `CPU_SCALE_REPLICAS`).
- **Double execution**: approving twice, on both channels, or after an ignore
  re-ran the fix. Decisions are now claimed atomically (`awaiting_approval` only).
- Failed remediations (kubectl/DB errors) are no longer marked resolved; the
  incident stays open for retry.
- Auto-resolved incidents now update the original Slack message (timestamp was
  missing); recording the timestamp no longer overwrites a concurrent decision.
- Similar-incident search ignored snake_case metric names (`slow_query` produced
  no tokens).
- The event loop no longer blocks on LLM calls, monitor polling, Slack or Twilio.
- `opensre_incident_outcomes_total` records final outcomes for every path; the
  Grafana "Incidents by Outcome" panel uses it.
- Real-mode Kubernetes and database monitors implemented (were no-ops).
- Mock-key mode is fully offline (no requests sent to a real LLM API).
- Unparseable audits default to confidence 0 (was 75); the critique node uses
  `AUTO_APPROVE_MIN_CONFIDENCE` instead of a hard-coded 80.
- SQLite connections are now closed; Discord embed fields are length-limited;
  the cooldown map is pruned; Discord counts as a configured channel; Slack shows
  "Analyzing..." instead of "None"; tests no longer write to the repo root.
- Console output is forced to UTF-8, fixing a `UnicodeEncodeError` crash when
  printing the banner/emojis on a non-UTF-8 (cp1252) Windows console.
- WhatsApp alerts no longer instruct users to "reply approve" (there was no
  inbound handler); they now point to Slack/Telegram for approval.
- The decision node now ties autonomous action to the self-critique confidence
  score instead of an unreachable severity branch (monitors only emit breaches,
  so `severity == "low"` was never produced in the live loop).
- Human approval no longer re-runs the full LangGraph pipeline (and a second
  Claude call) — it routes directly to execution.
- `BaseMonitor.severity` is now a `@staticmethod` (removes the `__new__` hack in
  `main.py`) and guards against a zero threshold.

## [1.2.0]
- Prometheus `/metrics` endpoint and Grafana service in docker-compose.
- Automatic blameless post-mortem generation after incident resolution.

## [1.1.0]
- Telegram and WhatsApp notifications; multi-channel parallel dispatcher.
- Fingerprint-based alert deduplication.

## [1.0.0]
- Initial release: LangGraph state machine, Claude root cause analysis,
  Slack human-in-the-loop, SQLite persistence, Docker, simulation mode.
