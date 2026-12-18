# First real trial: one Power BI report, a real Snowflake account, real Claude Code

This guide takes you from a clean Linux machine to one migrated report, in three stages that each add one risk:

| Stage | Policy | What it proves | Touches Snowflake? |
|---|---|---|---|
| 1 Synthetic | `max_data_mode: prototype_synthetic` | The real report parses, the rules and the AI translate it, the app is built | No |
| 2 Real, no deploy | `max_data_mode: real`, `deploy.allowed: false` | Fields exist in Snowflake, the app's numbers match Power BI (reconcile) | Reads only the listed tables |
| 3 Deploy | `deploy.allowed: true` (a dev schema) | The app deploys, runs as the viewer, rolls back on failure | Creates one Streamlit app |

Do stage 1 first with every report you try; move a report to the next stage only when the stage before it ended
without escalation. Everything below is **one report**; start with a simple one (see step 3.1).

The tool never grants privileges, never creates roles, policies or integrations, and never writes to source
tables. Everything in section 2 is done by a Snowflake admin, by hand, after reading it.

---

## 1. The Linux machine (once)

You need: git access to the private repo, an Anthropic API key, and a Snowflake service user (section 2) for
stages 2 and 3.

```bash
# uv (Python project manager; installs Python 3.12 by itself)
curl -LsSf https://astral.sh/uv/install.sh | sh
# Claude Code (the program pbimig launch starts for each AI step)
curl -fsSL https://claude.ai/install.sh | bash
# Snowflake CLI (stages 2 and 3)
uv tool install snowflake-cli
# the tool
git clone https://github.com/BadAtMaths/pbi-migrator.git && cd pbi-migrator
uv sync
uv run pytest -q                          # every test should pass
uv run evals/run_evals.py --level all     # every gate should say OK
```

**Anthropic API key.** Unattended runs read it from the environment; there is no browser login. Keep it in
your secrets store or shell profile, never in the repo, a migration folder, `policy.yaml` or a config file:

```bash
export ANTHROPIC_API_KEY=...              # e.g. in ~/.bashrc, or from your secrets manager
claude --version                          # Claude Code is installed
```

If Claude Code is installed somewhere else, set `PBIMIG_CLAUDE=/path/to/claude` or pass `--claude`.

**Measure the AI once before the first report** (costs money, see section 6):

```bash
uv run evals/run_evals.py --level all --runs 1 --live --model sonnet --max-usd 1
```

`l1_ai_dax_accuracy` says how many of the 11 hard DAX cases the translator gets right; `l1_ai_cost_usd` what it
cost. If it fails with "not signed in", the API key is not set in this shell.

---

## 2. The Snowflake side (an admin does this, once)

### 2.1 A service user with key-pair authentication

```bash
mkdir -p ~/.snowflake/keys && cd ~/.snowflake/keys
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out pbimig_key.p8 -nocrypt
openssl rsa -in pbimig_key.p8 -pubout -out pbimig_key.pub
chmod 600 pbimig_key.p8
```

The admin creates the user and sets its public key (the text between the BEGIN/END lines of `pbimig_key.pub`):

```sql
CREATE USER PBIMIG_SVC TYPE = SERVICE DEFAULT_ROLE = PBIMIG_READER;
ALTER USER PBIMIG_SVC SET RSA_PUBLIC_KEY = 'MIIBIjANBgkq...';
```

`~/.snowflake/connections.toml` (then `chmod 600 ~/.snowflake/connections.toml`):

```toml
[pbimig_dev]
account = "MYORG-DEV"
user = "PBIMIG_SVC"
authenticator = "SNOWFLAKE_JWT"
private_key_file = "/home/<you>/.snowflake/keys/pbimig_key.p8"
role = "PBIMIG_READER"
warehouse = "WH_APPS_XS"
```

```bash
snow connection test -c pbimig_dev        # must show Status OK, your account and PBIMIG_READER
```

### 2.2 Two roles, least privilege

| Role | Used by | Needs |
|---|---|---|
| Reader (`snowflake.role`) | check-fields, reconcile (stage 2+) | USAGE on the warehouse, database and schema; SELECT on exactly the tables in `snowflake.read_tables` |
| Deployer (`deploy.role`) | deploy (stage 3) | USAGE on the app database, schema, warehouse and compute pool; CREATE STREAMLIT on the app schema |

A sketch for the admin to adapt and run by hand (names from your `policy.yaml`):

```sql
CREATE ROLE PBIMIG_READER;
GRANT USAGE ON WAREHOUSE WH_APPS_XS TO ROLE PBIMIG_READER;
GRANT USAGE ON DATABASE SALES_DB TO ROLE PBIMIG_READER;
GRANT USAGE ON SCHEMA SALES_DB.MART TO ROLE PBIMIG_READER;
GRANT SELECT ON TABLE SALES_DB.MART.SALES TO ROLE PBIMIG_READER;      -- one line per table in read_tables

CREATE ROLE PBIMIG_DEPLOYER;                                          -- stage 3 only
GRANT USAGE ON DATABASE APPS_DB TO ROLE PBIMIG_DEPLOYER;
GRANT USAGE ON SCHEMA APPS_DB.STREAMLIT_DEV TO ROLE PBIMIG_DEPLOYER;
GRANT CREATE STREAMLIT ON SCHEMA APPS_DB.STREAMLIT_DEV TO ROLE PBIMIG_DEPLOYER;
GRANT USAGE ON WAREHOUSE WH_APPS_XS TO ROLE PBIMIG_DEPLOYER;
GRANT USAGE ON COMPUTE POOL POOL_APPS_XS TO ROLE PBIMIG_DEPLOYER;

GRANT ROLE PBIMIG_READER TO USER PBIMIG_SVC;
GRANT ROLE PBIMIG_DEPLOYER TO USER PBIMIG_SVC;
```

### 2.3 Caller's rights apps (the default, and required for reports with RLS)

The app runs every query as the **viewer** (restricted caller's rights), so Snowflake row access policies apply
to each viewer. This needs:
- the **container runtime**: a compute pool (`deploy.compute_pool`); deploy switches the app to it;
- **caller grants**: an admin with MANAGE CALLER GRANTS grants the deployer role CALLER USAGE on the source
  database and schema and CALLER SELECT on the tables. Follow Snowflake's page "Restricted caller's rights"
  (docs.snowflake.com, Streamlit section) for the exact statements;
- Streamlit 1.53.1 or later: deploy writes `requirements.txt`. If the container runtime must download it from PyPI,
  the admin creates an external access integration and you list it in `deploy.external_access_integrations`.

The connection uses the viewer's **default role**: viewers must have a default role that can read the tables.
For a report with RLS, the row access policies must already exist in Snowflake (a human creates them).

---

## 3. One report

### 3.1 Pick it

Save candidate reports as PBIP (Power BI Desktop: File → Save as → Power BI Project; in Options → Preview
features turn on the TMDL and PBIR formats), put them in one folder, and score them:

```bash
uv run pbimig inventory --root ~/reports --out ~/reports/inventory
```

Start with a `simple` tier report, Snowflake sources only, no RLS. Never copy a `.pbix` or the `.pbi/` cache folders
(they hold data rows): the tool refuses a `.pbix` and skips `.pbi/`.

### 3.2 Golden exports (needed from stage 2)

For each key visual, in Power BI: the visual's "…" → Export data → **Summarized data** → CSV. Note the slicer
selections at the time of export. Use the report's critical KPIs and a few visuals with and without a slicer
selection. Put the files in one folder (e.g. `~/reports/sales/golden/`). These files contain real numbers:
keep them on the trial machine, never in git.

### 3.3 Config and policy

Copy `runtime/migration_config.example.yaml` and `runtime/policy.example.yaml` next to the report and fill them in.
The visual ids for `golden` (`visual:<id>`) and the slicer names for `selections` come from stage 1's
`output/report_map.json` and `output/app/sql/queries.json` (`params`), so fill `golden` after stage 1.

---

## 4. Running the three stages

Each stage uses a **new migration folder** (the policy is fixed for the life of a folder):

```bash
uv run scripts/new_migration.py --name sales-s1 --pbip ~/reports/sales/pbip \
  --config ~/reports/sales/migration_config.yaml --policy ~/reports/sales/policy_s1.yaml
cd migrations/sales-s1
uv run pbimig launch --model sonnet --max-usd 2
```

`launch` runs every phase. Each AI step is one Claude Code session limited to this folder's permissions and
guard. It ends with exit code 0 (done), 1 (escalated: read `output/ESCALATION.md`) or 2 (wrong command).
`--until <phase>` stops after that phase, and starting `launch` again continues where it stopped.

**Stage 1 (synthetic).** Policy: `max_data_mode: prototype_synthetic`, `deploy.allowed: false`, `golden: []` in the
config. To see the app on made-up data, from the repo folder:

```bash
uv run streamlit run migrations/sales-s1/output/app/streamlit_app.py
```

Check `output/report_map.json` (status and reason per item), `output/MIGRATION_REPORT.md`, `logs/usage.json` (cost).

**Stage 2 (real data, no deploy).** Policy: `max_data_mode: real`, the `snowflake` section, `deploy.allowed: false`.
Config: the `golden` entries. Pass `--golden ~/reports/sales/golden` to `new_migration.py`. The run checks every field
against Snowflake, switches the app to real data (cutover) and compares with the golden exports. Read
`output/reconciliation_report.md`: it holds counts and differences, never data values.

**Stage 3 (deploy to a dev schema).** Policy: `deploy.allowed: true` with the deploy section. Look before it deploys:

```bash
uv run pbimig launch --until reconcile --model sonnet --max-usd 2
uv run pbimig deploy --dry-run            # writes output/app/snowflake.yml, changes nothing in Snowflake
uv run pbimig launch --model sonnet --max-usd 2
```

`logs/deploy.json` shows every step. A failed deploy rolls back; `rollback_failed` means a human must look in
Snowflake at once.

---

## 5. When it stops

| You see | Meaning | Do |
|---|---|---|
| Exit 1, `output/ESCALATION.md` | A gate failed or the policy does not allow the next step | Read it: it says what a human must decide. After fixing the cause, create `input/escalation_resolved.yaml` with the two lines it gives (`run_id`, `escalation`) and run `launch` again |
| "the AI could not run: Claude Code is not signed in" | `ANTHROPIC_API_KEY` is not set in this shell | Set it, run `launch` again |
| "Snowflake CLI (snow) not found" / connection failed in preflight | Section 2.1 | Fix the connection, start a new folder |
| `audit/guard_denials.jsonl` has lines | The agent tried something it may not do (and was stopped) | Bring the file back to the builder: each line is a new eval case |

---

## 6. Cost

Every AI step is capped by `--max-usd` per session and is retried at most 3 times. `logs/usage.json` lists every
session with its cost and tokens; `output/metrics.json` carries the total. A report the rules translate fully needs
only the report-writer session. The live eval (`--live`) starts about 13 sessions per run (11 DAX cases, one
injection case, one fixture). With `--max-usd 1` the worst case is about 3 × that in dollars per run, including
retries; the real cost is known after the first `--runs 1`.

---

## 7. What to bring back to the builder

No data rows, no golden files, no keys. From each migration folder: `logs/trace.jsonl`, `logs/usage.json`,
`logs/warnings.md`, `logs/merge_translations.json`, `output/metrics.json`, `output/report_map.json`,
`output/reconciliation_report.md`, `output/MIGRATION_REPORT.md`, `output/ESCALATION.md`, `audit/guard_denials.jsonl`,
and `evals/results/<run_id>.json` from the live eval. Every wrong result or escalation becomes a new eval case
(anonymised), and the report (anonymised, definitions only) can join the holdout set.

Things the documentation could not settle, to note on the first real run: the JSON that `snow connection test`
returns, `snow sql` output with several statements, and `ALTER STREAMLIT … RENAME TO` with a fully qualified name
(used when an existing app is replaced).
