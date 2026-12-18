# src/

Python package `pbimig`: everything that can be plain code (deterministic) lives here.
Every module gets pytest tests in `tests/`.

| Module | What it does | Status |
|---|---|---|
| `__init__.py` | `pbimig` command (subcommands from runtime/CLAUDE.md) | all built |
| `parse_pbip.py` | PBIP folder → `parsed/*.json`, dependency graph, scope lock, coverage | built |
| `tmdl.py` | TMDL text → tree of nodes | built |
| `model_parser.py` | TMDL tree → `model.json` (tables, measures, sources, relationships, RLS) | built |
| `pbir.py` | PBIR JSON → `report.json` (pages, visuals, fields, filters, bookmarks) | built |
| `dax_refs.py` | Which measures/columns/tables a DAX expression uses | built |
| `m_sources.py` | Which connectors / Snowflake objects a Power Query (M) expression uses | built |
| `text_flags.py` | Flags report text that looks like instructions to an AI | built |
| `../runtime/.claude/settings.json` + `hooks/guard.py` | runtime lockdown: dontAsk permission rules + a PreToolUse guard (fail closed, denials in `audit/`) | built (graded by `guard_cases.jsonl`) |
| `preflight.py` | `pbimig preflight`: phase-0 checks of a migration folder → `logs/preflight.json` | built |
| `migration_folder.py` | creates `migrations/<name>/` (used by `scripts/new_migration.py`) | built |
| `policy.py`, `migration_config.py`, `yaml_rules.py` | validate `policy.yaml` and `migration_config.yaml` (strict: unknown keys and secrets refused) | built |
| `policy_gates.py` | `pbimig check-policy --phase plan\|cutover\|deploy`: cumulative gates → `logs/policy_<phase>.json` (graded by `policy_cases.jsonl`) | built |
| `translate_rules.py` | `pbimig translate-rules`: parsed JSON → one rule request per visual → `output/app/sql/*.sql`, `output/translations.json`, AI batch files | built |
| `ai_request.py` | What the AI translator gets per visual: output columns, DAX, filters, slicer markers, allowed tables and columns, joins | built |
| `ai_check.py` | May AI-written SQL enter the app? Reads it word by word against an allow-list, then runs it on made-up data in DuckDB | built |
| `merge_translations.py` | `pbimig merge-translations`: checks the AI's answers, adds the good ones, sends the others back with the reason (graded by `merge_cases.jsonl`). `pbimig check-translations`: the same checks, changing nothing | built |
| `launch.py` | `pbimig launch`: `run` with each AI step done by a headless Claude Code session (`claude -p --agent`), only the folder's own settings; cost and tokens per session in `logs/usage.json`; no API key or no program escalates at once | built |
| `dax_rules/` | DAX → SQL rule library: one query per visual; `blocked.yaml` checked first; unknown patterns return `no_rule` (→ AI), never a guess. Covers SUM/COUNT/DISTINCTCOUNT/iterators, DIVIDE, CALCULATE with column filters and ALL(fact), VAR/RETURN, TOTALYTD/DATESYTD/SAMEPERIODLASTYEAR | built |
| `synth_data.py` | `pbimig synth-data`: synthetic CSV per table from definitions (keys join, filter values seeded, seeded RNG) | built |
| `check_fields.py` | `pbimig check-fields`: needed tables/columns → Snowflake names, checked against INFORMATION_SCHEMA metadata → `parsed/field_map.json` | built |
| `reconcile.py` | `pbimig reconcile`: each golden CSV vs the visual's query at the same slicer state (and RLS role) → `output/reconciliation.json` (counts only, no data values) | built |
| `build_pages.py` | `pbimig build-pages`: Streamlit app from the PBIR layout (rows from y, columns from width), `visual_map.yaml` and the translated queries → `output/app/`, `output/pages.json`. Report text enters code only via `repr()` | built |
| `deploy.py` | `pbimig deploy [--dry-run]`: re-checks the deploy gate, writes `output/app/snowflake.yml`, verifies account + deploy role, overwrite only if allowed, USAGE grants only, rollback on failure → `logs/deploy.json` (graded by `deploy_cases.jsonl`) | built |
| `metrics.py` | `pbimig metrics`: per-run numbers from the run's own files (parse summary, report_map, reconciliation, trace, deploy log, usage) → `output/metrics.json`; missing source = null (graded by `metrics_cases.jsonl`) | built |
| `plan.py` | `pbimig plan`: phase 2 in one command (check-fields, plan gate, `report_map.json`, `parsed/file_plan.md`); replaces the spec-drafter subagent | built |
| `report_map.py` | `output/report_map.json` from parsed JSON, translations.json and pages.json; refreshed by plan, translate-rules, build-pages; `status_change` trace events | built |
| `cutover.py` | `pbimig cutover`: app exists, policy allows real data, check-fields on Snowflake metadata, cutover gate, then only the MODE line changes → `logs/cutover.json` (graded by `cutover_cases.jsonl`) | built |
| `trace.py` | scripts' own trace events in `logs/trace.jsonl` (only inside a run: state.json has a run_id) | built |
| `run.py` | `pbimig run`: drives every phase, pauses for AI steps (`logs/agent_tasks.json`), stops on dangerous report text, writes `ESCALATION.md` (graded by `run_cases.jsonl`) | built |
| `state.py` | `pbimig state start\|done\|escalate`: run_id, resume point, phase passes only with its evidence file, policy-skipped phases, escalation held until `input/escalation_resolved.yaml` (graded by `state_cases.jsonl`) | built |
| `inventory.py` | `pbimig inventory`: scan a folder of reports (PBIP projects, lone .pbix files), parse + rule-translate each in a temp folder, flags (RLS, non-Snowflake, DirectQuery, heavy M, needs AI, blocked, …), score from `POINTS`, tier → `inventory.json/.csv/.md` | built |
