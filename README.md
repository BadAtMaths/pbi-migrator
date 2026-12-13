# pbi-migrator

Migrates production Power BI reports (PBIP format) to Streamlit in Snowflake apps.
Read `CLAUDE.md` for the full design. Status: **skeleton + eval harness only**.

## Folders
| Folder | What goes there |
|---|---|
| `src/pbimig/` | Plain-code parts of the tool (parser, policy checks, reconcile, deploy, ...) |
| `templates/` | Files copied into generated apps (helpers, page template, SQL templates, visual map) |
| `runtime/` | **The product**: instructions, skills, subagents and settings for the migration agent. Copied into each migration folder. No builder notes in here (no README on purpose). |
| `evals/` | Evaluation harness, datasets, fixtures, graders, baseline |
| `scripts/` | Helper scripts (e.g. create a migration folder) |
| `tests/` | pytest tests for `src/` and for the graders |

## Everyday commands
```
uv sync                                   # install/update dependencies into .venv
uv run pytest                             # run all unit tests
uv run evals/run_evals.py --level all     # run the evals and compare with evals/baseline.json
```
