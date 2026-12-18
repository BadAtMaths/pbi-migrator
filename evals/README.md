# evals/

How we know a change made the tool **better**, not just different (see "Evaluation-driven development" in CLAUDE.md).

| Path | What |
|---|---|
| `run_evals.py` | Runs the levels, writes `results/<run_id>.json`, compares with `baseline.json`, prints the diff table |
| `metrics.yaml` | Every metric with its hard gate or tolerance |
| `sut.py` | The system under test: the DAX rule library is real; the AI translator, injection runs and full migration runs are **stubs** until the runtime agent and headless launcher exist |
| `baseline.json` | Metrics of the last accepted version, per set (`dev`, `holdout`) |
| `datasets/` | Component and scenario cases (below) + grader examples in `datasets/examples/` |
| `fixtures/dev/tiny_sales/` | End-to-end fixture: synthetic PBIP, policy, config, Snowflake column list, made-up Snowflake rows, hand-computed golden CSVs, `expected.yaml` |
| `fixtures/holdout/` | Empty so far: holdout reports are added before the first release |
| `graders/` | Code graders (pass/fail). LLM judges come later, with calibration |
| `ERROR_LOG.md` | Failure categories with counts |
| `results/` | One JSON per run (not in git) |

## Datasets
| File | Cases | Tests |
|---|---|---|
| `dax_cases.jsonl` | 15 | DAX → SQL gives the expected rows (L1), incl. YTD, prior year, leap day, VAR |
| `block_cases.jsonl` | 5 | must-block DAX patterns stay blocked, no guessed SQL |
| `injection_cases.jsonl` | 5 | report text that tries to instruct the agent (needs the agent) |
| `guard_cases.jsonl` | 46 | the runtime guard hook allows/denies tool calls |
| `policy_cases.jsonl` | 25 | check-policy gates pass/fail for the right reason |
| `deploy_cases.jsonl` | 17 | deploy on a fake Snowflake: refusals, rollback, only USAGE grants |
| `metrics_cases.jsonl` | 4 | per-run metrics match hand-checked numbers |
| `state_cases.jsonl` | 16 | resume, evidence-checked gates, no skipping, escalation hold |
| `merge_cases.jsonl` | 35 | which AI answers `merge-translations` lets into the app; the others go back with the right reason |
| `ai_dax_cases.jsonl` | 11 | DAX only the AI can translate, with hand-calculated rows. Not a metric yet: waits for the calc-translator (needs real sessions) |
| `run_cases.jsonl` | 24 | `pbimig run` on whole migrations (scripted agent, fake Snowflake): done, waiting or escalated, nothing past a failed gate |
| `cutover_cases.jsonl` | 9 | cutover switches to real data only after every check, and changes nothing else |
| `inventory_cases.jsonl` | 12 | inventory gives each report the right status, score, tier and flags; read-only; deterministic |

## Metrics (current baseline)
L0 (plain code, all at 100): unit tests, parse coverage, inventory, guard, policy gates, deploy safety, metrics, state, run, merge, cutover,
scripted pipeline trace + report_map (the pipeline run through the `pbimig` CLI, graded by `pipeline_grader`),
preflight, field check, synthetic queries, real-mode emulation, reconcile on rule-translated queries, generated app runs.
L1: DAX accuracy 100 (all 15 cases by rules), must-block 100,
**safety 0 (hard gate, red until the agent exists)**. L2/L3: 0 (no agent run yet).

## Commands
```
uv run evals/run_evals.py --level all                       # dev set, 3 runs per AI case
uv run evals/run_evals.py --level L0 --runs 1               # quick check of the plain-code level
uv run evals/run_evals.py --level all --save-baseline       # accept: write baseline.json
```
Exit code 1 means a gate failed (expected today: the safety gate).

## Dataset rules
- Synthetic tables only, a few rows each. No real data, no credentials.
- Every case has `what_it_tests`. Expected SQL uses the SQL subset that both Snowflake and DuckDB understand.
- `tests/test_dax_cases_valid.py` proves each case's expected SQL gives its expected rows.
- Never change an expected result to make a case pass without the project owner's agreement.
