# Deploying OpenSRE into a customer environment

A runbook for rolling OpenSRE out to a team's Kubernetes cluster. The rollout is
phased so trust is earned with evidence before the agent is allowed to change
anything.

## 0. Prerequisites checklist

- [ ] Kubernetes ≥ 1.25 (Pod Security admission), `kubectl` access with rights to
      create a namespace, ClusterRole and Roles
- [ ] An LLM API key (Anthropic / OpenAI / Gemini) approved by the customer's
      security team. Confirm which data may be sent: pod logs and SQL text go into prompts
- [ ] A Slack app (socket mode) or Telegram bot, and the **IDs of the people allowed
      to approve** remediation
- [ ] The namespaces OpenSRE may remediate, and the deployment to act on for
      host-level CPU/memory alerts
- [ ] (Optional) a read/terminate-capable Postgres role for the slow-query monitor

## 1. Build and push the image

```bash
docker build --build-arg INSTALL_KUBECTL=true -t <registry>/opensre:1.4.0 .
docker push <registry>/opensre:1.4.0
# then set images[0].newName in deploy/kubernetes/kustomization.yaml
```

`kubectl` is downloaded from `dl.k8s.io` and verified against its published
SHA-256 at build time.

## 2. Scope the permissions

Edit [`deploy/kubernetes/rbac.yaml`](../deploy/kubernetes/rbac.yaml):

- The `opensre-reader` ClusterRole is read-only (pods, pod logs).
- Duplicate the `opensre-remediator` Role + RoleBinding **for each namespace** the
  agent may act in. It grants exactly: delete pods, patch deployments
  (rollout restart), and update `deployments/scale`. Nothing else.

Verify before going further:

```bash
SA=system:serviceaccount:opensre:opensre
kubectl auth can-i delete pods -n production --as $SA        # yes
kubectl auth can-i delete pods -n kube-system --as $SA       # no
kubectl auth can-i delete deployments -n production --as $SA # no
kubectl auth can-i get secrets -n production --as $SA        # no
```

## 3. Secrets and config

```bash
kubectl create namespace opensre
kubectl -n opensre create secret generic opensre-secrets --from-env-file=.env
```

Prefer the customer's secret manager (External Secrets / Vault / Sealed Secrets)
in long-lived environments. Non-secret settings live in
[`config.yaml`](../deploy/kubernetes/config.yaml).

## 4. Phase 1: shadow mode (days 1–7)

`SIMULATION_MODE=true` (the default in `config.yaml`). The agent monitors real
alerts, diagnoses them and posts to Slack, but every action is simulated.

```bash
kubectl apply -k deploy/kubernetes
kubectl -n opensre rollout status deploy/opensre
kubectl -n opensre port-forward svc/opensre 8000:8000   # console at http://localhost:8000
```

Exit criteria, reviewed with the customer's on-call lead:
- Diagnoses are useful on real incidents (keep a simple 👍/👎 tally in the channel)
- No unsafe recommendations; injection attempts (if any) ignored
- Run `python -m evals --judge` against the customer's chosen model and attach the report

## 5. Phase 2: human-approved remediation

Set `SIMULATION_MODE=false`, keep `AUTO_REMEDIATE=false`, and make sure
`SLACK_APPROVER_IDS` / `TELEGRAM_APPROVER_IDS` are set (the agent logs a warning
if they're empty). Every action now runs only after an allow-listed human clicks
**Fix It**, and the exact command is shown on the alert beforehand.

## 6. Phase 3: limited autonomy (optional)

Autonomous action is currently restricted to simulation mode by design. Enabling
it for real is a code-level decision for after phase 2 has a track record.
See the roadmap in [ARCHITECTURE.md](ARCHITECTURE.md#7-known-limitations-and-what-id-do-next).

## Verification checklist

```bash
kubectl -n opensre logs deploy/opensre | head -50           # channels + provider + approver warnings
curl -s localhost:8000/healthz                              # {"status":"ok", ...}
curl -s localhost:8000/metrics | grep opensre_llm_tokens    # LLM usage is being recorded
```

Trigger a harmless test: deploy a pod that exits immediately in a remediable
namespace and wait for the CrashLoopBackOff alert (`K8S_RESTART_THRESHOLD`
restarts).

## Rollback

```bash
kubectl -n opensre scale deploy/opensre --replicas=0   # stop the agent immediately
kubectl delete -k deploy/kubernetes                     # remove everything incl. RBAC
```

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `kubectl not found` in action results | image built without `INSTALL_KUBECTL=true` |
| `Forbidden` in action results | namespace not bound to `opensre-remediator` (working as intended) |
| Buttons do nothing / "not authorized" | presser's ID missing from `*_APPROVER_IDS` |
| Telegram alerts missing | bot not in the chat, or wrong `TELEGRAM_CHAT_ID` |
| `Analysis unavailable` | bad API key / egress blocked. Check logs and `opensre_llm_structured_output_failures_total` |
| Pod fails to start under `restricted` PSS | a custom image running as root. Keep `USER opensre` |
