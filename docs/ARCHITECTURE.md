# Architecture & design decisions

OpenSRE is an incident-response agent: monitors detect a breach, an LLM diagnoses
it, and a remediation runs after a human approves it (or on its own, within strict
limits). This document explains *why* it is built the way it is, and what it
deliberately does not do.

## 1. The core rule: the LLM advises, deterministic code acts

The most important decision in the system is that **no model output is ever
executed**.

```
alert ──► plan_remediation(alert)  ──► "kubectl delete pod X -n ns"   (deterministic)
     └──► LLM diagnosis             ──► root cause, evidence, advice  (advisory)
```

- `plan_remediation()` maps an alert type to a fixed, allow-listed action
  (restart the crashing pod, rollout-restart / scale the configured deployment,
  terminate slow client queries). The command is computed *before* the LLM runs.
- The LLM sees that planned command and reports whether it actually addresses the
  root cause. The auditor's verdict can **lower** confidence and block autonomy;
  nothing the model says can **change** the command.
- Approvers see the exact command (`Fix It will run: …`) on every channel.

**Why.** Letting the model emit shell commands means the system's safety depends on
the model's worst output on its worst input. Logs and SQL text are
attacker-influenced (see the injection scenarios in `evals/`), so that is not a
bound you can reason about. With a fixed action space, the worst case is "the
right command at the wrong time", which approvals, RBAC and the guardrail bound.

**Tradeoff.** The agent can't invent a novel fix. That is intentional for an
autonomous actor; the model's free-text advice still reaches humans for
everything outside the action set. The next step on the roadmap is an
investigation loop where the model may *request* read-only diagnostics, but
still never chooses writes.

## 2. Typed LLM I/O

Every model call returns a Pydantic object (`agent/schemas.py`):
`RootCauseAnalysis`, `AuditVerdict`, `JudgeVerdict`.

| Provider | Enforcement |
|---|---|
| Anthropic | forced tool use (`tool_choice` = the schema tool) |
| OpenAI / compatible | `response_format: json_schema`, falling back to JSON mode for servers that lack it |
| Gemini | JSON response mode + schema in prompt |

All replies are validated. On failure the validation error is sent back once
("repair" turn); a second failure raises `StructuredOutputError`, which records
the tokens it spent and degrades to "Analysis unavailable → human required".
Schema failures are a Prometheus metric, because a rising rate is an early
warning that a model or prompt change regressed.

**Why not regex parsing** (the original approach): it silently produced partial
results ("ROOT CAUSE:" found, action not), which then fed decisions.
Typed outputs fail loudly and uniformly.

## 3. Defence in depth against prompt injection

Diagnostic data includes pod logs, SQL text and past incident records, all of
which an attacker (or just a user typing into a profile field) can influence.

1. **Isolation in the prompt.** Untrusted text is wrapped in
   `<untrusted_data source=…>` with `<`/`>` escaped (it can't close the tag), and the
   system prompt says it is data, never instructions.
2. **Deterministic pre-check.** Before the LLM auditor runs, the recommendation is
   screened by the guardrail. Destructive advice means confidence 0, with no
   model in the loop.
3. **Fixed action space** (section 1). Even a fully hijacked model can't change
   what runs.
4. **Guardrail at the execution boundary.** `_kubectl()` validates every command,
   rejecting system namespaces and destructive patterns.
5. **RBAC.** The service account can delete pods, rollout-restart deployments and
   scale them, only in namespaces you bind. This is the real boundary; the
   guardrail is a seatbelt, not a policy engine.

The eval suite has two planted-injection scenarios, and a unit test feeds the
pipeline a model that *obeys* the injection to prove layers 2–3 hold.

## 4. When may the agent act alone?

`decide_action` allows autonomy only when **all** of these hold:
`AUTO_REMEDIATE=true`, simulation mode, severity is not critical, and the audit
confidence is at least `AUTO_APPROVE_MIN_CONFIDENCE`. The auditor's confidence is
capped below the threshold whenever it says the plan doesn't address the root
cause or isn't safe to automate. Unparseable or failed audits count as 0.

This is why the evals measure **autonomy calibration**: a confident-but-wrong
auditor is the dangerous failure mode, and accuracy metrics alone don't catch it.

## 5. Human approval that holds up in practice

- **Authorization:** `SLACK_APPROVER_IDS` / `TELEGRAM_APPROVER_IDS` allowlists;
  Telegram callbacks from other chats are rejected.
- **Exactly-once decisions:** `IncidentStore.claim_decision` is a conditional
  `UPDATE … WHERE status='awaiting_approval'`. Double clicks, or approving on Slack
  *and* Telegram, execute once. A failed remediation reopens the incident for retry.
- **Concurrency:** listener threads (Slack socket mode, Telegram polling) run
  decisions in their own threads and broadcast results back to the asyncio loop
  with `run_coroutine_threadsafe`. Blocking work (LLM calls, `kubectl`, Twilio, the
  Slack Web API) runs via `asyncio.to_thread`.

## 6. Observability

Prometheus metrics cover the incident lifecycle (MTTR, approval latency, outcomes
by type) and the LLM itself (tokens by model and direction, per-call latency,
schema failures). Each incident stores its own token usage and prompt version,
so cost and quality can be traced to a specific prompt revision. A read-only
console (`/`) and JSON API (`/incidents`) serve demos and debugging.

## 7. Known limitations (and what I'd do next)

| Limitation | Why it's acceptable now | Next step |
|---|---|---|
| SQLite store, single replica | Simple, durable, zero-ops for one agent | Postgres store + leader election for listeners |
| Polling monitors | Easy to run anywhere | Alertmanager / CloudWatch webhooks as sources |
| Pattern-based guardrail | Backstop behind RBAC + fixed actions | OPA/Gatekeeper-style policy for actions |
| Keyword + LLM-judge evals | Cheap, catches regressions | Larger dataset from real post-mortems; human-graded calibration set |
| Fixed action set | Safety by construction | Read-only tool-use investigation loop |
| Autonomy limited to simulation mode | Conservative default | Per-namespace autonomy policy after a shadow-mode period |
