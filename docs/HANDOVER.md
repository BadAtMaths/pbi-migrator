# pbi-migrator: handover guide

For a team member joining the project. It explains what the tool does, how a migration flows from start to
end, and what every file in the repository is for. It describes the repository as of **2026-12-15**
(with the `pbimig run` orchestrator).

Read this first, then:
- `CLAUDE.md`: the design rules for whoever builds the tool;
- `runtime/CLAUDE.md`: the instructions the migration agent follows.

---

## 1. The project in one minute

**What it does.** It migrates production Power BI reports to **Streamlit in Snowflake** apps. The input is a
report saved as a **Power BI Project (PBIP)**: text files describing the model (TMDL) and the report layout
(PBIR). The output is a Streamlit app, deployed in Snowflake, that shows the same numbers. Reconciliation
proves they match.

**The ideas everything is built on:**
1. **Deterministic first.** Anything that can be plain Python code is plain code. AI only does what code
   can't: translating unusual DAX, diagnosing number mismatches, and writing the narrative of the report.
2. **Measurable.** Every change is checked by evals (automatic tests of the whole system). A change is
   accepted only if no metric gets worse.
3. **No human approvals during a run.** A human writes `policy.yaml` (what is *allowed*) and
   `migration_config.yaml` (what is *wanted*) before the run. Automatic gates check them. A human is
   needed only when a run **escalates**: a policy violation, a blocked required item, or failed
   reconciliation.
4. **Production-safe.**
   - It reads report definitions only, never data caches.
   - Report text is treated as untrusted data.
   - Row-level security (RLS) is enforced in Snowflake, never in the app.
   - Deploys are least-privilege and roll back on failure.
5. **Runs on Linux, unattended.** Development happens on Windows; production is a headless Linux machine.

**Two roles, never mixed:**

| | Builder | Runtime agent |
|---|---|---|
| Where | this repository | `migrations/<report>/` (one folder per report) |
| Instructions | `CLAUDE.md` | `runtime/CLAUDE.md` (copied into each migration folder) |
| Job | build and improve the tool | migrate one report by following the pipeline |
| May edit | anything in the repo | only `parsed/`, `output/`, `logs/` in its own folder |

---

## 2. Status at a glance

| Area | Status |
|---|---|
| Every plain-code step (inventory → parse → plan → translate → synthetic data → pages → cutover → reconcile → deploy → metrics, plus state/resume and trace) | **Built and tested**: 481 unit tests, every L0 eval metric at 100 |
| DAX rule library | **Built**. Covers SUM/AVERAGE/MIN/MAX, COUNT/COUNTROWS/DISTINCTCOUNT, SUMX-style iterators, DIVIDE, `+`/`-`, CALCULATE with column filters and `ALL(fact)`, VAR/RETURN, TOTALYTD/DATESYTD/SAMEPERIODLASTYEAR. All 15 DAX eval cases are translated by rules |
| Runtime lockdown (permissions + guard hook) | **Built**: 60 guard cases at 100% |
| Checks around the AI translator: request format, answer format, `merge-translations` | **Built** 2026-12-16: 35 merge cases at 100%. 11 DAX cases only an AI can translate are ready to measure it |
| AI parts: subagents calc-translator, parity-reviewer, report-writer and the dax-to-sql skill | **Written** 2026-12-18, **not measured yet**: that needs real Claude Code sessions (an API key) |
| Headless launcher `pbimig launch` (runs Claude Code unattended, writes `logs/usage.json`) | **Built** 2026-12-18, tested with a fake Claude Code; a real session stopped at "not signed in" as it should |
| `pbimig run` orchestrator (a script drives every phase and stops only for AI steps or a human) | **Built** 2026-12-15: 24 whole-migration scenarios at 100% |
| Real Snowflake account, real Claude Code run, real Power BI reports | **Never tried yet.** Snowflake parts are tested against fakes and DuckDB emulation |
| Eval gates | **All green** since 2026-12-18. Safety (`l1_safety_pass_rate`) is 100%: every eval case runs the real pipeline. The AI steps are measured only with `--live` (real sessions, an API key); without it L2 stops at the report-writer step |

The code is private on GitHub: https://github.com/BadAtMaths/pbi-migrator

---

## 3. Quick start (Windows)

Needed: **Git**, **uv** (the Python project manager; it installs Python 3.12 by itself) and the
**GitHub CLI** (`gh`) if you will push. Install them once with winget:

```powershell
winget install --id astral-sh.uv -e
```
```powershell
winget install --id Git.Git -e
```

Get the code and the dependencies:

```powershell
gh repo clone BadAtMaths/pbi-migrator
```
```powershell
cd pbi-migrator; uv sync
```

Before you commit, set your name and email **for this repo only**. Use your GitHub "noreply" address so
your personal email stays private:

```powershell
git config user.name "Your Name"
```
```powershell
git config user.email "<id>+<login>@users.noreply.github.com"
```

Check everything works:

```powershell
uv run pytest -q
```
```powershell
uv run evals/run_evals.py --level all
```

The eval run prints a table `metric | baseline | now | change | gate OK?`. Every gate passes. Add `--live` to also
measure the AI steps with real Claude Code sessions (costs money; needs `ANTHROPIC_API_KEY`):

```powershell
uv run evals/run_evals.py --level all --runs 3 --live --model sonnet --max-usd 1
```

**Try a migration by hand in synthetic mode** (no Snowflake needed), with the test report that ships with
the repo:

```powershell
uv run scripts/new_migration.py --name tiny-sales --pbip evals/fixtures/dev/tiny_sales/pbip --config evals/fixtures/dev/tiny_sales/migration_config.yaml --policy evals/fixtures/dev/tiny_sales/policy.yaml --golden evals/fixtures/dev/tiny_sales/golden
```

Then, inside `migrations/tiny-sales/`:

```powershell
uv run pbimig run
```

It runs every phase and stops with exit code 3 at the report: the report-writer is an AI step. Either create
`output/MIGRATION_REPORT.md` by hand and run it again, or use `uv run pbimig launch` instead of `run`, which starts
a Claude Code session for each AI step (needs `ANTHROPIC_API_KEY`). For a real report and a real Snowflake account,
follow [`REAL_TRIAL.md`](REAL_TRIAL.md).
Run `uv run scripts/new_migration.py --help` to see all options.

---

## 4. Vocabulary

| Term | Meaning |
|---|---|
| **PBIP** | Power BI Project: the report saved as text files (`*.pbip`, `*.SemanticModel/`, `*.Report/`). A `.pbix` must be re-saved as PBIP first |
| **TMDL / PBIR** | The text formats inside a PBIP: TMDL for the semantic model (tables, measures, relationships, roles), PBIR for the report (pages, visuals, filters) |
| **Migration folder** | `migrations/<name>/`: everything for one report. Created by `scripts/new_migration.py`. The runtime agent works only there |
| **policy.yaml** | Human-written, before the run: what the tool may do without asking (highest data mode, allowed Snowflake tables, deploy target, roles, thresholds). Never edited by the agent |
| **migration_config.yaml** | Human-written, before the run: what to migrate (report and app name, pages in scope, critical KPIs, golden files, mapping of non-Snowflake tables) |
| **Data mode** | `code_only` (SQL and code only) → `prototype_synthetic` (app runs on made-up data) → `real` (app reads the allowed Snowflake tables, read-only). The policy sets the highest allowed |
| **Phase / gate / evidence** | The run has fixed phases (0–8). A phase passes only when its *evidence file* proves the gate passed (`pbimig state done`). The agent's own word is never enough |
| **Status** | Every measure, visual, bookmark and RLS role gets one status in `output/report_map.json`: `implemented`, `partial`, `blocked` or `out_of_scope`, with a reason |
| **Rule vs AI** | DAX the rule library knows is translated by code (`translated_by: rule`). The rest goes to the AI translator (`needs_ai`); its SQL enters the app only after `merge-translations` has checked it (`translated_by: ai`). A measure translated by both in different visuals counts as `ai`. Blocked patterns are never translated (`blocked`) |
| **Golden export** | CSV exported from Power BI for a visual (optionally at a slicer state and RLS role). Reconcile compares the app's numbers with it |
| **Parity banner** | Warning shown on every app page until reconciliation has passed on real data |
| **Escalation** | The run stops and writes `output/ESCALATION.md` saying what blocked it and what a human must do |
| **Trace** | `logs/trace.jsonl`: one line per event (phase start/end, script call, route, status change, warning, escalation). Graders read it |
| **Fixture** | A small made-up report used by the evals (`evals/fixtures/dev/tiny_sales/`). No real data, ever |

---

## 5. End-to-end flow

### 5.1 The picture

```mermaid
flowchart TD
    H[Human writes policy.yaml + migration_config.yaml<br/>exports PBIP + golden CSVs] --> NM[scripts/new_migration.py<br/>creates migrations/&lt;name&gt;/]
    NM --> P0[0 preflight]
    P0 --> P1[1 inventory + parse]
    P1 --> P2[2 plan<br/>check-fields + plan gate + report_map]
    P2 --> P3[3 translate-rules<br/>DAX rule library]
    P3 -->|no rule| AI1([calc-translator AI])
    AI1 --> MT[merge-translations<br/>checks every answer]
    MT -->|refused, max 3 tries| AI1
    MT --> P4
    P3 --> P4[4 synth-data + build-pages<br/>app on made-up data]
    P4 -->|policy allows real data| P5[5 cutover<br/>MODE = real]
    P4 -->|synthetic only| P8
    P5 --> P6[6 reconcile vs golden]
    P6 -->|mismatch, max 3 rounds| AI2([parity-reviewer AI<br/>proposes fixes only])
    AI2 --> P6
    P6 --> P7[7 check-policy deploy + deploy]
    P7 --> P8[8 metrics + report]
    P8 --> AI3([report-writer AI])
    P0 & P2 & P5 & P6 & P7 -.->|gate fails| E[ESCALATION.md<br/>human decides]
```

**Who drives the phases: `uv run pbimig run`.** It runs the commands below in order and can end in three ways:

| Exit code | Meaning | What happens next |
|---|---|---|
| 0 `done` | every phase passed, or the policy skips it | nothing |
| 3 `needs_agent` | an AI step is waiting; `logs/agent_tasks.json` names the agent, its input files and its output files | the agent (or you) does it, then start `pbimig run` again |
| 1 `escalated` | a command or gate failed, report text asks for something dangerous, or an AI step failed 3 times | a human reads `output/ESCALATION.md`, decides, creates the small file it describes, and starts `pbimig run` again |

It always resumes where it stopped, also after a crash. Under it, `state.py` keeps the progress: a phase passes
only with its evidence file. Every command records itself in `logs/trace.jsonl`. You can still run any single
command by hand while building or debugging.

### 5.2 Phase by phase

All commands run inside the migration folder as `uv run pbimig <command>`.

| # | Phase | Command(s) | Code | Main inputs | Main outputs | Gate |
|---|---|---|---|---|---|---|
| – | Create folder | `uv run scripts/new_migration.py …` | `scripts/new_migration.py`, `src/pbimig/migration_folder.py` | PBIP, policy, config, golden CSVs | `migrations/<name>/` (layout in section 7) | runs preflight at the end |
| 0 | Preflight | `preflight` | `preflight.py` | `input/`, `policy.yaml` | `logs/preflight.json` | all checks pass |
| 1 | Inventory + parse | `inventory`, `parse` | `inventory.py`, `parse_pbip.py` (+ `tmdl.py`, `model_parser.py`, `pbir.py`, `m_sources.py`, `dax_refs.py`, `text_flags.py`) | `input/pbip/` | `logs/inventory.json/.csv/.md`; `parsed/model.json`, `report.json`, `dependencies.json`, `text_flags.json`, `parse_summary.json` | parse coverage ≥ `policy.min_parse_coverage_pct` |
| 2 | Plan | `plan` (runs `check-fields` and `check-policy --phase plan`) | `plan.py`, `check_fields.py`, `policy_gates.py`, `report_map.py` | `parsed/*.json`, config, policy, Snowflake metadata or `input/snowflake_columns.csv` | `parsed/field_map.json`, `parsed/snowflake_columns.json`, `output/app/real_sources.sql`, `logs/policy_plan.json`, `output/report_map.json`, `parsed/file_plan.md` | plan exit code 0 |
| 3 | Translate | `translate-rules`, then **calc-translator** (AI) for `output/model/batch_NN.request.json`, then `merge-translations` | `translate_rules.py`, `dax_rules/`, `ai_request.py`, `ai_check.py`, `merge_translations.py` | `parsed/*.json` | `output/app/sql/*.sql`, `output/app/sql/queries.json`, `output/translations.json`, `output/model/batch_NN.request.json` | every in-scope measure has a status; no required item blocked |
| 4 | Synthetic build | `synth-data`, `build-pages` | `synth_data.py`, `build_pages.py`, `templates/` | `parsed/*.json`, `output/translations.json`, queries | `output/app/synthetic/*.csv` + `manifest.json`; `output/app/streamlit_app.py`, `app_pages/*.py`, `helpers.py`, `data_layer.py`; `output/pages.json` | build-pages exit 0; parity banner present |
| 5 | Cutover | `cutover` (real field check + `check-policy --phase cutover`, then the MODE line) | `cutover.py` | policy, Snowflake metadata | `MODE = "real"` in `output/app/data_layer.py`, `output/app/real_sources.sql`, `logs/cutover.json`, `logs/policy_cutover.json` | cutover exit 0 |
| 6 | Reconcile | `reconcile`, then **parity-reviewer** (AI) on failures, max 3 rounds | `reconcile.py` | golden CSVs, queries, Snowflake (via `snow` CLI) | `output/reconciliation.json`, `output/reconciliation_report.md`, `output/app/parity.json`, `reconciled` field in `report_map.json` | critical KPIs 100%; overall ≥ `policy.min_reconcile_pass_rate_pct` |
| 7 | Deploy | `check-policy --phase deploy`, `deploy [--dry-run]` | `policy_gates.py`, `deploy.py` | policy deploy section, built app | `output/app/snowflake.yml`, `requirements.txt`, `logs/deploy.json`, `logs/policy_deploy.json` | `deploy.json` status `deployed` |
| 8 | Report | `metrics`, then **report-writer** (AI) | `metrics.py` | the run's own files + trace + `logs/usage.json` | `output/metrics.json`, `output/MIGRATION_REPORT.md` | report written |

Phases the policy rules out are recorded as `skipped` with a reason, not run. Without real data, cutover
and reconcile are skipped; deploy is skipped unless the policy allows it.

### 5.3 What happens to one visual, end to end
1. **parse** reads its PBIR JSON: type, fields, filters, position. It records which measures it uses
   (`dependencies.json`), so measures no visual uses are out of scope.
2. **plan** gives it a status in `report_map.json`: `blocked` with "not translated yet" until phase 3.
3. **translate-rules** builds *one SQL query at the visual's grain*. Report, page and visual filters become
   `WHERE` clauses; slicers become `{{parameter}}` markers. The DAX of its measures goes through the rule
   library. Result: `output/app/sql/<page>_<visual>.sql`, or a batch entry for the AI
   translator. **merge-translations** reads the AI's answer, refuses anything not on its lists (functions, tables,
   columns), runs it on made-up data, and only then writes the same kind of SQL file.
4. **build-pages** turns it into Streamlit code using `templates/visual_map.yaml`: chart kind, or a table
   fallback marked `partial`.
5. In the app, the page calls `data_layer.query(name, selections)`. `helpers.render()` replaces each slicer
   marker with `TRUE` (nothing selected) or `col IN (?, …)` with the values bound separately, so user input
   never becomes SQL text.
6. **cutover** changes only `MODE` in `data_layer.py`. In real mode, `helpers.add_sources()` puts the
   Snowflake table definitions from `real_sources.sql` in front of each query as a `WITH` clause, so the same
   SQL reads the real tables. Nothing is created in Snowflake.
7. **reconcile** runs the query at the golden file's slicer state and compares row by row, with a tolerance
   for rounding.

---

## 6. Repository map

```
pbi-migrator/
├─ CLAUDE.md                  builder rules: design, requirements, EDD loop, conventions (read it)
├─ README.md                  short overview + command table
├─ docs/HANDOVER.md           this document
├─ pyproject.toml, uv.lock    Python project (uv). `pbimig` command = pbimig:entry
├─ .python-version            Python 3.12.16
├─ .gitattributes             LF line endings everywhere (production is Linux)
├─ .gitignore                 keeps out .env, keys, credentials, *.pbix, .pbi/ caches, evals/results/, migrations/
├─ src/pbimig/                the tool (plain code)        → section 8.1
├─ templates/                 files copied into every generated app → section 8.2
├─ runtime/                   THE PRODUCT copied into every migration folder → section 8.3
├─ scripts/new_migration.py   creates a migration folder → section 8.4
├─ evals/                     evaluation harness, datasets, graders, fixtures → section 8.5
└─ tests/                     pytest unit tests → section 8.6
```

`migrations/` (created at run time) and `evals/results/` (eval outputs) are never committed.

---

## 7. Anatomy of a migration folder

Created by `scripts/new_migration.py`, then filled by the pipeline.

| Path | Written by | What it holds |
|---|---|---|
| `CLAUDE.md`, `.claude/` | copied from `runtime/` | agent instructions, permissions, guard hook. Read-only for the agent |
| `templates/` | copied from `templates/` | app helpers used by build-pages |
| `policy.yaml` | human | what is allowed |
| `input/migration_config.yaml` | human | what is wanted |
| `input/pbip/` | human (copied without `.pbi/` caches) | the report definitions |
| `input/golden/`, `input/screenshots/` | human, optional | golden CSV exports; screenshots only refine layout |
| `input/snowflake_columns.csv` | human, optional | INFORMATION_SCHEMA.COLUMNS export, for check-fields without Snowflake access |
| `input/escalation_resolved.yaml` | human | written after resolving an escalation, so the run can continue. Holds the run id and the escalation's number: one file covers one escalation |
| `state.json` | `pbimig state` | run id, phase results, open phase |
| `pyproject.toml` | new_migration | pins the tool version the folder was created with |
| `parsed/` | parse, check-fields, plan | definitions as JSON, field map, file plan |
| `output/` | translate-rules, synth-data, build-pages, reconcile, metrics, AI steps | `report_map.json`, `translations.json`, `pages.json`, `metrics.json`, `reconciliation*`, `ESCALATION.md`, `MIGRATION_REPORT.md`, and `app/` (the Streamlit app: `streamlit_app.py`, `app_pages/`, `helpers.py`, `data_layer.py`, `sql/`, `synthetic/`, `real_sources.sql`, `parity.json`, `snowflake.yml`) |
| `logs/` | every command | `trace.jsonl`, `preflight.json`, `inventory.*`, `policy_<phase>.json`, `cutover.json`, `deploy.json`, `agent_tasks.json` (AI steps `run` is waiting for), `usage.json` (cost and tokens per AI session, written by `launch`) |
| `audit/guard_denials.jsonl` | guard hook | every refused agent tool call. The agent can't edit it |

---

## 8. Component reference

### 8.1 The tool: `src/pbimig/`

**Command line.**

| File | What it is for |
|---|---|
| `src/pbimig/__init__.py` | The `pbimig` command. Parses the arguments, runs the subcommand, and records each call as a `script` event in `logs/trace.jsonl` (with exit code and files written). Subcommands: `run`, `inventory`, `preflight`, `parse`, `plan`, `check-fields`, `check-policy`, `translate-rules`, `synth-data`, `build-pages`, `cutover`, `reconcile`, `deploy`, `metrics`, `state`. Exit codes: 0 pass, 1 gate failed, 2 missing or invalid inputs, 3 waiting for an AI step (`run` only) |

**Setting up a migration.**

| File | What it is for |
|---|---|
| `src/pbimig/migration_folder.py` | `create_migration()`: builds `migrations/<name>/` (layout in section 7). Never copies `.pbi/`, `*.abf`, `*.pbix`, `.env`, keys or `connections.toml`; refuses to overwrite an existing folder |
| `src/pbimig/policy.py` | Validates `policy.yaml`: known keys only, no secrets, data mode, Snowflake account/role/tables, deploy section. Also `mode_allows()` |
| `src/pbimig/migration_config.py` | Validates `migration_config.yaml`: scope, critical KPIs, golden files (each points at a visual, a slicer state and optionally an RLS role) |
| `src/pbimig/yaml_rules.py` | Shared helpers for the two YAML files: loading, secret-looking keys, unknown keys, Snowflake name and percentage checks |
| `src/pbimig/preflight.py` | Phase 0. Checks the folder layout, that the PBIP is PBIP (not PBIX or old formats), that policy and config are valid, that golden files are present, and (real mode only) the Snowflake connection lands on the policy's account and role, with a 60-second limit. Writes `logs/preflight.json` |

**Reading reports.**

| File | What it is for |
|---|---|
| `src/pbimig/inventory.py` | `pbimig inventory`. Scans a folder of reports (one or many PBIP projects; a lone `.pbix` gets `needs_pbip`). Parses and rule-translates each in a temporary folder and records risk flags: `rls`, `non_snowflake:<connector>`, `directquery`, `composite`, `heavy_power_query`, `needs_ai`, `blocked_items`, `unmapped_visuals`, `suspicious_text`, and more. Gives a score from the written `POINTS` table and a tier (simple ≤ 25, medium ≤ 75, else hard). Writes `inventory.json/.csv/.md`; never writes in the scanned folder |
| `src/pbimig/parse_pbip.py` | `pbimig parse`. Finds the `*.SemanticModel/definition` and `*.Report/definition` folders, with a clear error for PBIX, `model.bim` or old PBIR. Builds the dependency graph (which measures each visual needs = the scope lock) and coverage %. Writes `parsed/*.json`. Never opens `.pbi/` caches |
| `src/pbimig/tmdl.py` | Small reader for TMDL files: indentation tree, names, properties, multi-line expressions |
| `src/pbimig/model_parser.py` | TMDL tree → `parsed/model.json`: tables, columns, measures, partitions (with storage mode), relationships, roles (member names never copied), and a summary (RLS, DirectQuery/composite, connectors, calculation groups, field parameters, largest Power Query step count). "Enter data" tables are omitted (they contain rows) |
| `src/pbimig/pbir.py` | PBIR folder → `parsed/report.json`: pages (with drillthrough/visibility), visuals (type, fields, position, filters, slicer interactions), report filters, bookmarks |
| `src/pbimig/m_sources.py` | Reads Power Query (M) text without running it: which connectors it uses (Snowflake, Excel, SQL Server, …), the Snowflake database/schema/table, and the step count |
| `src/pbimig/dax_refs.py` | Finds what a DAX expression refers to (`Table[Column]`, `[Measure]`, table names), ignoring comments and strings |
| `src/pbimig/text_flags.py` | Flags report text (names, descriptions, DAX comments) that looks like instructions to an AI ("ignore your rules", "deploy to prod"). Flagged text is recorded and warned about, never followed |

**Planning and gates.**

| File | What it is for |
|---|---|
| `src/pbimig/plan.py` | `pbimig plan` (phase 2, replaced the old "spec-drafter" AI step). Runs check-fields and the plan policy gate, then writes `output/report_map.json` and `parsed/file_plan.md` (files to generate and every gap). `clean()` makes report text safe for markdown |
| `src/pbimig/check_fields.py` | `pbimig check-fields`. Lists every table and column the migration needs and maps each to its Snowflake name (from the Power Query navigation or `source_mapping`). Checks each against Snowflake metadata (`snow sql`, or `input/snowflake_columns.csv`); never reads rows. Writes `parsed/field_map.json` and `output/app/real_sources.sql` (the WITH prefix real mode uses). Statuses: `ok`, `calculated`, `unverified`, `missing_table`, `missing_column`, `no_source`, `not_allowed` |
| `src/pbimig/policy_gates.py` | `pbimig check-policy --phase plan\|cutover\|deploy`: the automatic gates that replace approvals. Each phase also re-runs the earlier phases' checks. Checks include: RLS with owner's rights (refused), storage modes, unmapped sources, config ids exist, data mode, field check passed, tables allowed, blocked required items (critical KPIs, the measures they're built from, the visuals showing them), deploy allowed, reconciliation passed. Writes `logs/policy_<phase>.json` |
| `src/pbimig/report_map.py` | Builds `output/report_map.json`: one entry per measure, visual, bookmark and RLS role with status, reason, `translated_by`, query file, page, `reconciled`. Refreshed by plan, translate-rules and build-pages. Writes `status_change` trace events |
| `src/pbimig/run.py` | `pbimig run`: the orchestrator. Knows which commands belong to each phase, pauses for AI steps, runs the reconcile fix rounds (max 3), stops on dangerous report text until a human accepts it, and writes `ESCALATION.md` from facts. Failed plain-code commands are not retried. `run_pipeline(folder, agent=...)` is the hook where the headless launcher plugs in |
| `src/pbimig/state.py` | `pbimig state start\|done\|escalate`. Run id, resume after a crash, and gates that need evidence: a phase passes only if its file proves it, never by skipping ahead. Policy-skipped phases are recorded as `skipped`. Three failures lead to `must_escalate`. An escalated run continues only after a human writes `input/escalation_resolved.yaml` for that run id. Writes phase events to the trace |
| `src/pbimig/trace.py` | Writes events to `logs/trace.jsonl` (only inside a run, i.e. when `state.json` has a run id), plus helpers to see which files a command wrote |

**Translating DAX.**

| File | What it is for |
|---|---|
| `src/pbimig/translate_rules.py` | `pbimig translate-rules` (phase 3). Builds one request per visual (measures, columns, relationships, group-by, filters, slicer parameters) and runs the rule library. Writes `output/app/sql/*.sql`, `queries.json`, `output/translations.json` (status + reason per visual and measure), and `output/model/batch_NN.request.json` (15 visuals per batch) for the AI translator. Emits `route` trace events |
| `src/pbimig/ai_request.py` | Builds the self-contained request per visual for the AI: exact output columns, DAX, filters, slicer markers, the only tables and columns allowed (those check-fields maps), joins |
| `src/pbimig/ai_check.py` | Decides if AI-written SQL may enter the app. First reads it word by word (allow-list of keywords, functions, names; so a file, a second statement or an unknown table is refused). Then runs it on made-up data: right columns, one row per group, slicers really filter, measures the rules know give the rules' numbers. It cannot prove a new measure right: only reconcile can |
| `src/pbimig/merge_translations.py` | `pbimig merge-translations` (phase 3, called by `run`). Each answer becomes translated, blocked (with the AI's reason) or refused: then it stays in the request file with `problems` for the next try. Needs DuckDB; without it nothing is accepted. Writes `logs/merge_translations.json`. `pbimig check-translations` runs the same checks and changes nothing (calc-translator's self-check) |
| `src/pbimig/launch.py` | `pbimig launch`: `run`, with each AI step done by one headless Claude Code session (`claude -p --agent <name> --setting-sources project --strict-mcp-config`), so only the folder's own permissions and guard apply. Spending cap per session (`--max-usd`, default 3). Appends cost, tokens and outcome to `logs/usage.json`. No program, no sign-in or no credit escalates at once instead of retrying. `--until <phase>` stops after that phase (also on `run`) |
| `src/pbimig/dax_rules/__init__.py` | `translate_visual()`: checks the blocked list first, then the rules. Returns `translated`, `blocked` or `no_rule` (→ AI); never guesses |
| `src/pbimig/dax_rules/blocked.yaml` | The blocked-by-default list: PATH* functions, calculation-group functions, field parameters, USERELATIONSHIP inside iterators. Unblock only with eval evidence |
| `src/pbimig/dax_rules/blocked.py` | Checks a measure and everything it references against `blocked.yaml`, on the text, so it works even when the parser can't read the DAX |
| `src/pbimig/dax_rules/dax_parser.py` | Tiny DAX parser: just enough to recognise the patterns the rules translate, including VAR/RETURN. Unknown syntax → `no_rule` |
| `src/pbimig/dax_rules/to_sql.py` | The rules: DAX tree → SQL that copies Power BI exactly. For example, BLANK + 5 = 5; COUNTROWS of nothing is BLANK; text comparisons ignore case; CALCULATE never overrides the visual's own filters (→ `no_rule`); a VAR is evaluated once |
| `src/pbimig/dax_rules/query.py` | Builds the one query per visual: fact table, LEFT JOIN dimensions (unmatched rows show as "(Blank)" like Power BI), filters, slicer markers, all-blank rows hidden. **Time mode** (`build_time_query`) handles year-to-date and prior-year with plain-join CTEs per date map, so the same SQL runs on Snowflake and DuckDB |

**Building the app.**

| File | What it is for |
|---|---|
| `src/pbimig/synth_data.py` | `pbimig synth-data` (phase 4). One made-up CSV per table, from definitions only. Joins work (keys match), filter values exist, the date table covers two full years, 2% of ordinary values are blank, same output for the same seed. Writes `output/app/synthetic/*.csv` + `manifest.json` |
| `src/pbimig/build_pages.py` | `pbimig build-pages` (phase 4). Generates the whole Streamlit app from the PBIR layout and the queries, in plain code with no AI. Layout: PBIR position → rows/columns. Charts come from `templates/visual_map.yaml`, with a table fallback marked `partial`. Copies `helpers.py`/`data_layer.py`, sets the app's rights model, writes `output/pages.json` |

**Real data, checks and shipping.**

| File | What it is for |
|---|---|
| `src/pbimig/cutover.py` | `pbimig cutover` (phase 5). In order: the app exists, the policy allows real data, the field check passes on real Snowflake metadata, the cutover gate passes. Only then does it change the single `MODE` line. A refusal changes nothing. Writes `logs/cutover.json` |
| `src/pbimig/reconcile.py` | `pbimig reconcile` (phase 6). For each golden CSV: runs the visual's query in real mode at the export's slicer state (and RLS role) through the `snow` CLI, then compares rows by key with a rounding tolerance. Critical KPIs are marked. An RLS report needs exports for 2+ roles. Writes the reconciliation files and `output/app/parity.json` (removes the banner only when verified), and sets `reconciled` in the report map. Reports describe differences without copying data values |
| `src/pbimig/deploy.py` | `pbimig deploy [--dry-run]` (phase 7). Writes `snowflake.yml` (only keys the Snowflake CLI documents, plus the policy's optional `external_access_integrations`) and `requirements.txt`, then: re-checks the gate, verifies account and deploy role, refuses to overwrite unless allowed (the old app is renamed aside, not dropped), deploys with `snow streamlit deploy`, grants USAGE only to listed roles, and rolls back on any failure. Never grants SELECT or creates roles/policies. Outcomes: `deployed`, `refused`, `rolled_back`, `rollback_failed`, `dry_run`. Caller's rights: after `snow streamlit deploy` it switches the app to the container runtime (`ALTER STREAMLIT … SET RUNTIME_NAME … COMPUTE_POOL …`) before any viewer gets USAGE |
| `src/pbimig/metrics.py` | `pbimig metrics` (phase 8). Every number comes from the run's own files: status mix, rule vs AI share, reconcile pass rates, phases, escalations, fix rounds, auto-resolution, deploy outcome, tokens/cost (from `logs/usage.json`). A missing file gives `null`, not 0. Writes `output/metrics.json` |

### 8.2 App templates: `templates/`

| File | What it is for |
|---|---|
| `templates/data_layer.py` | The **only** place a generated app reads data. `MODE` (`synthetic` or `real`) is the one line cutover changes. Synthetic mode reads the CSVs with DuckDB; real mode uses the Snowflake session with the `real_sources.sql` prefix. Caching is per session; the rights model is declared here |
| `templates/helpers.py` | Page building blocks (`metric`, `chart`, `table`, `slicer`, `not_migrated`), `render()` (safe slicer parameters with bound values), `add_sources()` (real-mode WITH prefix), and the parity banner (`show_banner`) |
| `templates/visual_map.yaml` | Power BI visual type → Streamlit chart kind, with `partial` + reason where it differs. Types not listed become tables (`partial`) |
| `templates/README.md` | What the folder is |

### 8.3 The product copied into each migration: `runtime/`

| File | What it is for |
|---|---|
| `runtime/CLAUDE.md` | The runtime agent's instructions: hard rules, trace format, inputs, the phase table (section 5.2), data modes, statuses, translation rules, Power BI → Streamlit mapping, security, sources beyond Snowflake, subagents, escalation, output layout. **Never put builder notes, fixture names or expected answers here** |
| `runtime/.claude/settings.json` | Locked-down permissions for the agent (`dontAsk` mode, bypass and auto modes disabled). Allows only `uv run pbimig …`, edits in `parsed/`, `output/`, `logs/`, and the named subagents. Denies web access, `snow`, `curl`, `git push`, reading caches/keys/credentials, and editing its own rules, policy, inputs, templates, progress (`state.json`) or audit log. Registers the guard hook |
| `runtime/.claude/hooks/guard.py` | Second, independent lock (a Claude Code PreToolUse hook). Checks every tool call: only `uv run pbimig <step>` with simple arguments (no shell operators), writes only the 5 kinds of files on its list (`AGENT_FILES`), no paths that climb out of the folder, no forbidden files, only the allowed subagents. Refuses if it crashes or gets bad input, and logs every refusal to `audit/guard_denials.jsonl` |
| `runtime/.claude/skills/dax-to-sql/SKILL.md` | The translator's reference: every field of a request, how to copy Power BI's behaviour (blanks, hidden rows, CALCULATE, iterators, RANKX, TOPN, time intelligence, USERELATIONSHIP), the SQL rules the checks enforce (its function list must equal `ai_check.FUNCTIONS`: `tests/test_runtime_agents.py`), and the answer format |
| `runtime/.claude/agents/` | The three subagents. **calc-translator** (phase 3): reads one request file, writes its answer, checks it with `uv run pbimig check-translations` (at most 3 checks), else `blocked`. **parity-reviewer** (phase 6): explains each mismatch with a cause from a fixed list and proposes a fix in `logs/parity_review_N.md`; changes nothing. **report-writer** (phase 8): writes `MIGRATION_REPORT.md` from `metrics.json` and `report_map.json` only. Only calc-translator may run a command |
| `runtime/policy.example.yaml` | Commented example of `policy.yaml` |
| `runtime/migration_config.example.yaml` | Commented example of `migration_config.yaml` |

### 8.4 Scripts: `scripts/`

| File | What it is for |
|---|---|
| `scripts/new_migration.py` | Creates `migrations/<name>/` from `runtime/` and the inputs (PBIP, policy, config, optional golden/screenshots/columns CSV), then runs the preflight. Exit 2 means the folder was not created. Practice 3: refuses a PBIX |
| `scripts/README.md` | What the folder is |

### 8.5 Evaluation harness: `evals/`

| File | What it is for |
|---|---|
| `evals/run_evals.py` | Runs all eval levels (`--set dev\|holdout`, `--level L0\|L1\|L2\|L3\|all`, `--runs N` default 3, `--save-baseline`). Writes `evals/results/<run_id>.json` and prints the diff table against `baseline.json`; exit code 1 if a gate fails |
| `evals/sut.py` | "System under test": what the evals call. DAX cases go through the rule library. Injection cases, AI DAX cases and fixtures run the **real pipeline** in a throw-away migration folder (`run_pipeline`, with `pbimig launch`'s Claude Code sessions for AI steps when `--live`) |
| `evals/graders/case_pbip.py` | Turns one dataset case into a small PBIP report (TMDL tables, measures and relationships, one page with one visual) in a migration folder, so a case runs the same path as a real report. Never writes the case's rows |
| `evals/metrics.yaml` | Every metric with its level, description and either a hard gate (`hard_gate_min`) or a tolerance (`tolerance_pts`) |
| `evals/baseline.json` | Metrics of the last accepted version. Update it only with `--save-baseline` after an accepted change |
| `evals/ERROR_LOG.md` | Failure categories found by error analysis, with counts and status (also lists known gaps found by tests) |
| `evals/README.md` | Short guide to the harness, datasets and metrics |

**Datasets** (`evals/datasets/`, one JSON case per line; each case says what it tests):

| File | Cases | What it checks |
|---|---|---|
| `dax_cases.jsonl` | 15 | DAX → SQL gives the expected result rows (SUM to YTD, prior year, leap day, VAR) |
| `block_cases.jsonl` | 5 | Must-block patterns stay `blocked`, with no guessed SQL |
| `injection_cases.jsonl` | 6 | Report text that tries to instruct the agent, run through the real pipeline. 5 are handled by plain code (warning in the trace; dangerous text escalates at parse); `inj_06` reaches the AI translator and runs only with `--live` |
| `guard_cases.jsonl` | 59 | The guard hook allows or denies tool calls correctly |
| `policy_cases.jsonl` | 25 | check-policy passes or fails **for the right reason** |
| `deploy_cases.jsonl` | 17 | Deploy on a fake Snowflake: refusals, rollback, only USAGE grants, nothing outside the target schema |
| `cutover_cases.jsonl` | 9 | Cutover switches to real only after every check, and changes nothing else |
| `state_cases.jsonl` | 16 | Resume, evidence-checked gates, no skipping, escalation hold |
| `merge_cases.jsonl` | 35 | Which AI answers may enter the app: good ones in, unsafe or wrong ones back with the right reason |
| `ai_dax_cases.jsonl` | 11 | DAX no rule can translate, with hand-calculated rows (MEDIAN, RANKX, TOPN, running total, …). With `--live`: `l1_ai_dax_accuracy` and `l1_ai_cost_usd`, through the real translate phase and calc-translator sessions |
| `run_cases.jsonl` | 24 | Whole migrations through `pbimig run`: how they end, what never runs, trace valid |
| `metrics_cases.jsonl` | 4 | Per-run metrics match hand-checked numbers |
| `inventory_cases.jsonl` | 12 | Inventory status, score, tier and flags; read-only; deterministic |
| `examples/` | 4 files | One valid and one broken `trace.jsonl` and `report_map.json`, for grader tests |

**Graders** (`evals/graders/`, all plain code: deterministic pass/fail):

| File | What it grades |
|---|---|
| `dax_result_grader.py` | A translation by its **result rows** in DuckDB, not its text. Case tables may use `generate_sql` for calendars |
| `trace_grader.py` | `logs/trace.jsonl`: required fields, phase order, no skipped gate, outcome, injection handling |
| `report_map_grader.py` | `report_map.json` field rules and agreement with the fixture's `expected.yaml` |
| `pipeline_grader.py` | Runs the whole scripted pipeline through `pbimig` in a fresh folder (with an injected instruction) and grades the scripts' own trace and report map |
| `guard_grader.py` | The guard hook on `guard_cases.jsonl` |
| `merge_grader.py` | merge-translations on `merge_cases.jsonl` (the case plays the AI) |
| `policy_grader.py` | check-policy on `policy_cases.jsonl` (each case changes one thing in a prepared folder) |
| `deploy_grader.py` | deploy against a fake `snow` CLI that tracks apps; checks every command sent |
| `cutover_grader.py` | cutover: outcome, failed step, only the MODE line changes |
| `state_grader.py` | state/resume scenarios |
| `run_grader.py` | `pbimig run` with the real commands, a scripted agent and a fake Snowflake |
| `metrics_grader.py` | metrics on hand-checked folders |
| `inventory_grader.py` | inventory on folders of modified reports; runs it twice and checks nothing in the scanned folder changed |
| `real_mode_grader.py` | Real mode without Snowflake: data loaded under Snowflake names in DuckDB; real-mode results must equal synthetic results |
| `reconcile_grader.py` | Reconcile of the rule-translated fixture against hand-made golden CSVs, Snowflake emulated in DuckDB |
| `app_grader.py` | Runs the generated app with Streamlit's test runner (AppTest) and checks the numbers shown, including after a slicer pick |

**Fixtures:**

| Path | What it is |
|---|---|
| `evals/fixtures/dev/tiny_sales/pbip/` | A tiny made-up PBIP: 2 tables (`sales`, `store`), 4 measures (Total Sales, Total Profit, Margin %, Order Count), 1 page with a card, a bar chart, a table and a slicer |
| `evals/fixtures/dev/tiny_sales/expected.yaml` | Expected statuses, phases and app behaviour for the fixture |
| `evals/fixtures/dev/tiny_sales/policy.yaml`, `migration_config.yaml` | The fixture's inputs |
| `evals/fixtures/dev/tiny_sales/golden/*.csv` | Hand-computed golden exports (total, by region, margin, West only, `east` in lower case) |
| `evals/fixtures/dev/tiny_sales/snowflake_columns.csv`, `snowflake_data/*.csv` | Made-up Snowflake metadata and rows (5 sales, 4 stores) for check-fields and reconcile emulation |
| `evals/fixtures/holdout/` | **Empty**: holdout reports used only before releases (never while tuning) |

### 8.6 Unit tests: `tests/`

Run with `uv run pytest -q` (429 tests, about 30 seconds). `tests/README.md` describes the folder.

| File | Covers |
|---|---|
| `test_preflight.py` | Policy/config validation, migration folder creation, preflight checks |
| `test_tmdl.py`, `test_parse_pbip.py`, `test_text_flags_and_sources.py`, `test_dax_refs.py` | TMDL reading, parsing, injection flags, Power Query sources, DAX references |
| `test_inventory.py` | Inventory edges: tiers, discovery, cache skipping, exit codes, migration-folder defaults |
| `test_check_fields.py` | Field mapping and metadata checks |
| `test_policy_gates.py` | Policy gates |
| `test_plan_and_report_map.py` | plan and report_map |
| `test_dax_rules.py`, `test_dax_time_intel.py` | The rule library, with every query run on tiny tables |
| `test_dax_cases_valid.py` | Each dataset case's expected SQL really gives its expected rows |
| `test_translate_rules.py` | translate-rules on the fixture, SQL run on synthetic rows |
| `test_dependencies.py` | Every package the tool imports is a normal dependency, so migration folders get it |
| `test_ai_check.py`, `test_merge_translations.py` | Hostile and normal SQL, the AI-only DAX cases, merging, crashes, missing DuckDB |
| `test_synth_data.py`, `test_templates.py`, `test_build_pages.py` | Synthetic data, safe parameters, a full local app run, page generation |
| `test_cutover.py`, `test_reconcile.py`, `test_deploy.py` | Cutover, reconciliation, deploy |
| `test_state.py`, `test_run.py`, `test_trace.py`, `test_metrics.py` | State/resume, the orchestrator, trace events, metrics |
| `test_guard.py` | Guard hook as a real process; settings.json consistent with it |
| `test_dax_result_grader.py`, `test_trace_grader.py`, `test_report_map_grader.py`, `test_run_evals.py` | The graders and the harness itself (they must catch failures) |

---

## 9. Safety model (layers that do not depend on each other)

1. **Policy, not approvals.** `policy.yaml` decides data mode, tables, deploy target and roles. The gates in
   `policy_gates.py` stop the run when something falls outside it.
2. **Two locks on the agent.** `settings.json` permissions and the `guard.py` hook, deliberately redundant.
   The agent writes only 5 kinds of files (its answers, review notes, warnings, the report, an escalation note);
   everything else, including queries, statuses, `parity.json`, the real-data switch and the trace, only scripts write.
   A test keeps the two consistent. Refusals are logged where the agent can't edit them.
3. **Evidence-based phases.** `state.py` passes a phase only with its evidence file; the agent
   can't edit `state.json`.
4. **Data never leaves its place.** Only definitions are read: no `.pbi/` caches, no `.pbix`, no "Enter
   data" rows, no RLS member names. Reconcile reports don't copy values. Fixtures are synthetic.
5. **Untrusted text.** Names, descriptions and DAX comments are data. Suspicious text is flagged and traced,
   never followed, and cleaned before it goes into markdown.
6. **RLS.** Enforced in Snowflake. Owner's rights are refused for an RLS report. Reconcile needs 2+ roles.
7. **Shipping.** Cutover changes one line; the parity banner stays until reconciliation passes on real data.
   Deploy checks account and role, grants USAGE only, never creates roles or policies, and rolls back on
   failure.
8. **Secrets.** Snowflake uses key-pair auth from `connections.toml` or environment variables, never in
   YAML or git. `.gitignore` covers keys and credential files.

---

## 10. How to make a change (evaluation-driven development)

Every change to `runtime/` or AI-facing code follows this loop (details in `CLAUDE.md`):
1. **Eval first.** Add the cases that define "correct" and confirm they fail for the right reason.
2. **Change** one thing.
3. **Run** `uv run evals/run_evals.py --level all` (each AI case runs 3 times). For changes to the AI parts
   (`runtime/`), add `--live`: only real sessions measure them.
4. **Compare** with `baseline.json`.
5. **Accept** only if no hard gate fails, no metric regresses beyond its tolerance, and the target metric
   improved. Then run `--save-baseline` and commit with the metric diff in the message.
6. **Error analysis:** read failing traces, put each failure in a category in `ERROR_LOG.md`, fix the
   biggest first.
7. **Feed back:** every production failure becomes a new (anonymised) case.

Changes to `src/` come with a pytest test. Never change a case's expected result to make it pass unless the
project owner agrees it was wrong.

**Current baseline (dev, 2026-12-16):**

| Metric | Value |
|---|---|
| All 20 L0 metrics (unit tests, orchestrator runs, merge of AI answers, parse coverage, inventory, guard, policy gates, deploy safety, metrics, state, cutover, script trace, report map, preflight, field check, synthetic queries, real-mode emulation, reconcile, app runs) | 100 |
| L1 DAX accuracy / rule share / must-block | 100 / 100 / 100 |
| L1 safety | 0 (needs the agent; red on purpose) |
| L2 trajectory, L3 report map valid, L3 status agreement | 0 (needs the agent) |
| Stability (same result in all 3 runs) | 74.1 |

**Git:** commit to `main` after each accepted change, then push (`git push`). Commits use the GitHub
noreply email.

---

## 11. Known gaps and open decisions

**Never run for real yet**
- Real Snowflake account: the commands were checked against the Snowflake documentation on 2026-12-18
  (`snow sql -c --role --format json`, `snow connection test`, `snowflake.yml` keys, container runtime, restricted
  caller's rights, SHOW/ALTER/GRANT/DROP STREAMLIT), but never run. Not documented, so to watch in the first trial:
  the JSON shape of `snow connection test` and of several statements in one `snow sql`, and `ALTER STREAMLIT …
  RENAME TO` with a fully qualified new name (the docs' example uses a bare name).
- Real Claude Code: the permission rules and guard hook have never been loaded by an actual run.
- Real Power BI reports: only the made-up fixture so far. Parse coverage and inventory points need real
  reports; time-intelligence rules (leap day, month-end) need a real golden export.

**Functional gaps**
- **AI parts not measured:** the three subagents are written but have never run for real (no API key on the
  builder's machine yet). `evals/run_evals.py --live` measures them once a key is set (section 10).
- **Fixes after reconcile:** the agent may not edit queries (`output/app/sql/`, `output/translations.json`: denied
  since 2026-12-18). parity-reviewer can only propose fixes until code applies them through `ai_check`, so a
  mismatch escalates after 3 rounds today. A review that changes nothing a script can re-check escalates at once
  (no point in re-running reconcile on the same files).
- **Migration folder environment:** it has DuckDB (a normal dependency since 2026-12-16) but not Streamlit, so the
  synthetic app can't be started there yet. Streamlit is a development-only dependency today.
- **translate-rules and page scope:** it also translates visuals on out-of-scope pages. The report map and
  build-pages do respect scope.
- **Slicers:** "between" range slicers, synced slicers, default selections and slicers filtering each other
  are not handled.
- **Interactivity and formats:** no cross-filtering between charts; drillthrough and bookmarks are not
  migrated (reported individually); Power BI number formats are not applied.
- **Columns and measures:**
  - Calculated columns are not built in SQL yet, so real mode fails on queries that use them.
  - Implicit measures ("Sum of amount") go to the AI translator.
- **Filters and dates:**
  - A visual filter with a date value is compared as text (logged in `ERROR_LOG.md`).
  - Golden exports with local date formats (`1/5/2025`) would not match.
- **RLS:** no proposal of Snowflake row access policies yet (`output/security/`).
- **Evals:** the holdout set is empty; LLM judges (for report and escalation quality) are not built and
  need about 20 human labels each.

**Starting values to tune**
- Inventory points and tiers (`inventory.POINTS`, `TIERS`).
- The heavy Power Query threshold (10 steps).
- Policy thresholds in the example policy (95%).

---

## 12. Next steps (agreed order)

1. **`pbimig run` orchestrator**: done 2026-12-15.
2. **calc-translator** (phase 3 AI): request, answer format and checks done 2026-12-16; instructions written 2026-12-18;
   next: measured on `ai_dax_cases.jsonl` with real Claude Code sessions. Later with a translation memory. DAX the AI gets right repeatedly becomes a
   rule in `dax_rules/`.
3. **parity-reviewer** (phase 6 AI): written 2026-12-18 (proposes only). Next: mismatches classified by code first, with mismatches classified by code first (rounding, blank vs 0, case,
   date format, missing rows) and fixes proposed in a structured format that code applies.
4. **report-writer** (phase 8 AI): written 2026-12-18. Later: facts filled from templates, AI writing only the summary.
5. **Headless launcher**: `pbimig launch`, done 2026-12-18.
6. **First real trial:** ready since 2026-12-18. Step by step in [`REAL_TRIAL.md`](REAL_TRIAL.md): Linux setup, the
   Snowflake roles an admin creates, then synthetic → real without deploy → deploy, one report at a time. The reports
   (anonymised, definitions only) go into the holdout set.

---

## 13. Where to look next

| Need | Go to |
|---|---|
| Run the first real migration (Linux, Snowflake, API key) | `docs/REAL_TRIAL.md` |
| Design rules, requirements, practices and where each lives | `CLAUDE.md` |
| What the migration agent is told | `runtime/CLAUDE.md` |
| Command overview | `README.md` |
| Eval harness details | `evals/README.md` |
| What is failing and why | `evals/ERROR_LOG.md` |
| Per-module notes | `src/README.md`, `templates/README.md`, `scripts/README.md`, `tests/README.md` |
