## What does this PR do?
A clear description of the change and the motivation behind it.

Closes #<issue-number>

## Type of change
- [ ] Bug fix (`fix:`)
- [ ] New feature (`feat:`)
- [ ] Documentation (`docs:`)
- [ ] Refactor / chore (`refactor:` / `chore:`)
- [ ] Tests (`test:`)

## Checklist
- [ ] `black .` passes
- [ ] `flake8 . --exclude venv/` passes
- [ ] `pytest` passes
- [ ] Added/updated tests for the change
- [ ] Updated docs (README / CHANGELOG) where relevant
- [ ] Runs in simulation mode without real cloud credentials
- [ ] Prompt / schema / agent-node changes: `PROMPT_VERSION` bumped and eval
      summaries (before → after) pasted below
- [ ] New remediation actions come from `plan_remediation` (never from LLM output)
      and the required RBAC is documented

## Screenshots / logs (optional)
```
paste here if relevant
```
