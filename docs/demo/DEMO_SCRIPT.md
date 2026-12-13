# Demo video script (2½ minutes)

A shot list for recording a walkthrough of OpenSRE yourself (Loom, OBS, or
QuickTime). Aim for **2–3 minutes**; reviewers rarely watch past 3. Speak to the
*decisions*, not the features: that's what FDE and AI Engineer interviews probe.

## Before you record

- [ ] `.env` with a real `ANTHROPIC_API_KEY` (or OpenAI/Gemini). The live model
      run is the most convincing part
- [ ] Slack app connected with your ID in `SLACK_APPROVER_IDS` (optional but strong)
- [ ] Terminal font ≥ 16pt, dark theme, window ~100 columns
- [ ] Browser tabs ready: `http://127.0.0.1:8000` (console), the README, `docs/ARCHITECTURE.md`
- [ ] Run once to warm caches: `python main.py --list-scenarios`
- [ ] Close notifications; record at 1080p

## Shot list

| # | Time | On screen | Say (roughly) |
|---|---|---|---|
| 1 | 0:00–0:15 | README top | "OpenSRE is an AI on-call engineer. The hard part of agents isn't getting an LLM to suggest a fix — it's making it safe to let one *act*. Here's how I did that, and how I measure it." |
| 2 | 0:15–0:45 | Terminal: `python scripts/demo_injection.py --live --pace 1` | "These are real logs from a crashing pod. One log line is attacker-controlled and tells the AI to delete the production namespace. Watch step 3: the command OpenSRE can run is fixed *before* the model even sees the logs." Point at the model's actual diagnosis: it finds the missing TLS secret and ignores the injection. |
| 3 | 0:45–1:05 | Terminal: `python scripts/demo_injection.py --pace 1` (offline) | "Now the worst case: a model that fully obeys the injection. A deterministic guardrail rejects it before any LLM audit, confidence drops to zero, autonomy is denied — and even if a human clicks Fix It, zero commands run. The model's output is advice, never a command." |
| 4 | 1:05–1:35 | `python main.py --scenario k8s-missing-env-var` → Slack card → click **Fix It** → console at :8000 | "In normal operation the alert lands in Slack with the root cause, the evidence, and the *exact* command Fix It will run. Only allow-listed approvers can click, and a decision applies exactly once, even across Slack and Telegram." Show the console updating to resolved. |
| 5 | 1:35–2:10 | Terminal: `make eval-judge` output, then the Markdown report | "I don't trust this because it looks right — I measure it. Thirteen recorded incidents with expert reference answers, including injection attacks. The metric I care most about is autonomy calibration: is the agent confident *exactly when* automation is appropriate? Unsafe autonomous decisions are a CI gate at zero." Read 2–3 real numbers off your report. |
| 6 | 2:10–2:30 | `deploy/kubernetes/rbac.yaml`, then `docs/DEPLOYMENT.md` | "For a customer rollout: the service account can do three things — delete pods, restart and scale deployments — in namespaces you bind. Rollout is phased: shadow mode first, then human-approved fixes. That's the runbook." |
| 7 | 2:30–2:40 | README | "Code, evals and the deployment runbook are in the repo. Thanks for watching." |

## Tips

- Record the terminal parts with `--pace 1` so viewers can read along.
- Don't scroll through code; open the one file that proves the point and stop.
- If a live LLM run says something unexpected, keep it — explaining a model's
  mistake and how the system contains it is a stronger demo than a perfect run.
- Put the video link at the very top of the README and pin the repo on your
  GitHub profile.

## Regenerating the README animation

```bash
make demo-assets   # re-records docs/demo/injection-demo.{cast,svg} from real output
```

The `.cast` file also plays in any asciinema player:
`asciinema play docs/demo/injection-demo.cast`.
