# Published eval reports

Reports committed here come from real runs of the eval suite — never edited by hand.

```bash
python -m evals --judge --judge-provider <other-provider>
cp evals/results/<timestamp>_<provider>_<model>.md docs/evals/
```

Name files `<provider>-<model>-<prompt_version>.md` so results can be compared
across models and prompt revisions. See [../EVALS.md](../EVALS.md) for what each
metric means and its caveats.
