# Security Policy

## Supported versions

OpenSRE is an active open-source project; security fixes target the `main` branch.

## Reporting a vulnerability

**Please do not open a public issue for security vulnerabilities.**

Instead, use GitHub's [private vulnerability reporting](https://github.com/Saimoguloju/OpenSRE-Autonomous-DevOps-Agent/security/advisories/new)
(Security → Report a vulnerability), or email the maintainer at
`sai.moguloju@elisiontec.com` with:

- a description of the issue and its impact,
- steps to reproduce, and
- any suggested remediation.

You can expect an acknowledgement within **5 business days** and a coordinated
disclosure once a fix is available.

## Security model & hardening notes

OpenSRE executes remediation actions against real infrastructure when
`SIMULATION_MODE=false`. The full threat model is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#3-defence-in-depth-against-prompt-injection).

- **LLM output is never executed.** Commands come from a fixed planner
  (`plan_remediation`); the model's advice is shown to humans and can only lower
  confidence. Logs, SQL text and past incidents are treated as untrusted prompt
  input (tagged + escaped) and the eval suite includes prompt-injection scenarios.
- **Least privilege is the real boundary.** Use the RBAC in
  [`deploy/kubernetes/rbac.yaml`](deploy/kubernetes/rbac.yaml) (delete pods,
  rollout-restart and scale deployments, only in namespaces you bind). The
  guardrail (`agent/guardrails.py`) is defence-in-depth, not a policy engine.
- **Approvals.** Set `SLACK_APPROVER_IDS` / `TELEGRAM_APPROVER_IDS`; when they are
  empty anyone who can see the alert can approve (a warning is logged). Decisions
  are applied at most once.
- **Data sent to the LLM provider.** Metric values, hostnames, pod logs and slow
  query text are included in prompts. Confirm this is acceptable for your data,
  or use a self-hosted OpenAI-compatible model via `OPENAI_BASE_URL`.
- **Unauthenticated console.** `/`, `/incidents`, `/metrics` and `/healthz` have no
  auth. They bind to `127.0.0.1` by default and docker-compose publishes them on
  localhost only; in Kubernetes use port-forward or an authenticating proxy.
- **Secrets** live in `.env` (git-ignored and excluded from the Docker build
  context) or a Kubernetes Secret. Never commit real tokens; rotate anything exposed.
- **Human-in-the-loop** is the default: autonomous action requires
  `AUTO_REMEDIATE=true`, simulation mode, non-critical severity and a high audit
  confidence.
