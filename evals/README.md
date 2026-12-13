# evals/

How we know a change made the tool **better**, not just different (see "Evaluation-driven development" in CLAUDE.md).

| Path | What |
|---|---|
| `run_evals.py` | Runs the levels, writes `results/<run_id>.json`, compares with `baseline.json`, prints the diff table |
| `metrics.yaml` | Every metric with its hard gate or tolerance |
| `sut.py` | The system under test (stub for now: returns nothing, so L1-L3 fail) |
| `baseline.json` | Metrics of the last accepted version, per set (`dev`, `holdout`) |
| `datasets/` | Component cases (`dax_cases.jsonl`, `injection_cases.jsonl`) + grader examples |
| `fixtures/dev/`, `fixtures/holdout/` | End-to-end reports with `expected.yaml` |
| `graders/` | Code graders (pass/fail). LLM judges come later, with calibration |
| `ERROR_LOG.md` | Failure categories with counts |
| `results/` | One JSON per run (not in git) |

## Commands
```
uv run evals/run_evals.py --level all                       # dev set, 3 runs per AI case
uv run evals/run_evals.py --level L1 --runs 1               # quick check of one level
uv run evals/run_evals.py --level all --save-baseline       # accept: write baseline.json
```
Exit code 1 means a gate failed.

## Dataset rules
- Synthetic tables only, a few rows each. No real data, no credentials.
- Every case has `what_it_tests`. Expected SQL uses the SQL subset that both Snowflake and DuckDB understand.
- `tests/test_dax_cases_valid.py` proves each case's expected SQL gives its expected rows.
- Never change an expected result to make a case pass without the project owner's agreement.
