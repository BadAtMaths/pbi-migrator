# pbi-migrator

Migrates production Power BI reports (PBIP format) to Streamlit in Snowflake apps.
Read `CLAUDE.md` for the full design and the rules of this repo.
**New to the project?** Start with [`docs/HANDOVER.md`](docs/HANDOVER.md): end-to-end flow and every component, with its path.
**Running a real report?** Follow [`docs/REAL_TRIAL.md`](docs/REAL_TRIAL.md).

**Status (2026-12-18):** every plain-code step of the pipeline is built and tested, the runtime's subagents are
written and `pbimig launch` runs a migration unattended. The AI parts have not been measured with real Claude Code
sessions yet, and nothing has run against a real Snowflake account yet.

## Pipeline commands (`uv run pbimig <command>`, run inside a migration folder)
| Phase | Command | What it does | Status |
|---|---|---|---|
| all | `run [--until <phase>]` | **the whole migration**: every phase in order, pausing only for AI steps (exit 3), escalating on failures (exit 1) | built |
| all | `launch [--until <phase>] [--model] [--max-usd]` | `run`, with each AI step done by a headless Claude Code session; cost per session in `logs/usage.json` | built |
| all | `state start\|done\|escalate` | run id, resume after a crash, a phase passes only when its evidence file proves it | built |
| 0 preflight | `preflight` | inputs present, PBIP (not PBIX), policy + config valid, golden files, Snowflake connection (real mode) | built |
| 1 parse | `inventory [--root <folder>] [--out <folder>]` | scan one or many reports: risk flags + complexity score + tier → `inventory.json/.csv/.md` | built |
| 1 parse | `parse` | TMDL + PBIR → `parsed/*.json` (definitions only, never data rows) | built |
| 2 plan | `plan` | check-fields + plan gate, then `report_map.json` (status per item) and `file_plan.md` | built |
| 2 plan | `check-fields` | every table/column mapped to a Snowflake name and checked against metadata | built |
| 2/5/7 | `check-policy --phase plan\|cutover\|deploy` | automatic gates instead of human approvals (RLS + owner's rights, sources, blocked items, …) | built |
| 3 translate | `translate-rules` | DAX pattern library → one SQL query per visual; the rest goes to the AI translator, whose answers `merge-translations` checks | built |
| 3 translate | `check-translations` | the same checks as `merge-translations`, changing nothing: the AI translator checks its own answer | built |
| 4 synthetic | `synth-data` | made-up CSVs from the model definitions | built |
| 4 synthetic | `build-pages` | generates the Streamlit app (layout, charts, slicers, parity banner, caching) | built |
| 5 cutover | `cutover` | real field check + cutover gate, then `MODE = "real"` in the data layer (nothing else) | built |
| 6 reconcile | `reconcile` | app queries vs golden Power BI exports, per slicer state and RLS role | built |
| 7 deploy | `deploy [--dry-run]` | Streamlit deploy via Snowflake CLI: policy target only, USAGE grants only, rollback | built |
| 8 report | `metrics` | per-run numbers from the run's own files | built |

Every command records itself in the run's `logs/trace.jsonl`, so the trace does not depend on the agent.

Not built yet: LLM judges and holdout fixtures.

## Folders
| Folder | What goes there |
|---|---|
| `src/pbimig/` | Plain-code parts of the tool (see `src/README.md`) |
| `templates/` | Files copied into generated apps: `helpers.py`, `data_layer.py`, `visual_map.yaml` |
| `runtime/` | **The product**: instructions and settings for the migration agent. Copied into each migration folder. No builder notes in here (no README on purpose). |
| `evals/` | Evaluation harness, datasets, fixtures, graders, baseline (see `evals/README.md`) |
| `scripts/` | `new_migration.py`: creates a migration folder |
| `tests/` | pytest tests for `src/`, templates and graders |

## Everyday commands
```
uv sync                                   # install/update dependencies into .venv
uv run pytest                             # run all unit tests
uv run evals/run_evals.py --level all     # run the evals and compare with evals/baseline.json
uv run scripts/new_migration.py --name my-report --pbip <pbip folder> --config <config.yaml> --policy <policy.yaml>
```

## Requirements
Windows or Linux, Python 3.12 via `uv`. Dependencies: `pyyaml`, `duckdb`; dev only: `pytest`, `streamlit`.
Real mode and deploy also need the Snowflake CLI (`snow`) with key-pair auth in `~/.snowflake/connections.toml`.
