"""Phase 2 gate: does every table and column the migration needs exist in Snowflake?

    uv run pbimig check-fields [--folder .]

1. Needed = columns used by in-scope measures and by visuals (fields, filters), the tables in-scope measures
   count, and the join columns between those tables.
2. Map each needed model table to a Snowflake table: from its Power Query source (Snowflake connector), or from
   migration_config.yaml source_mapping (any other source; it overrides). Columns map through their sourceColumn.
3. Snowflake metadata (names and types only, never rows):
     real mode   `snow sql` on <DB>.INFORMATION_SCHEMA.COLUMNS, only for tables in policy snowflake.read_tables
     otherwise   input/snowflake_columns.csv when a human supplied it, else every column is "unverified"
                 ("unverified" passes below real mode; cutover runs in real mode and checks again)
4. Writes parsed/snowflake_columns.json, parsed/field_map.json and, when the check passes,
   output/app/real_sources.sql (the WITH prefix real mode uses). Exit 0 = passed, 1 = failed, 2 = inputs missing.
"""

import csv
import json
import logging
import shutil
import subprocess
from pathlib import Path

from pbimig.migration_config import validate_config
from pbimig.policy import validate_policy
from pbimig.yaml_rules import InputError, is_sf_name, load_yaml

log = logging.getLogger(__name__)
SNOW_TIMEOUT_S = 120
FAILING = {"missing_table", "missing_column", "no_source", "not_allowed"}
# Snowflake types that can hold each Power BI type (a mismatch is only a warning: casts often work).
TYPE_FAMILIES = {
    "string": {"TEXT", "VARCHAR", "STRING", "CHAR", "CHARACTER"},
    "int64": {"NUMBER", "INT", "INTEGER", "BIGINT", "SMALLINT", "DECIMAL", "NUMERIC"},
    "double": {"NUMBER", "FLOAT", "DOUBLE", "REAL", "DECIMAL", "NUMERIC"},
    "decimal": {"NUMBER", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC"},
    "datetime": {"DATE", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "TIMESTAMP_TZ", "TIMESTAMP", "DATETIME"},
    "boolean": {"BOOLEAN"},
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def split_id(column_id: str) -> tuple[str, str]:
    """'column:sales[amount]' -> ('sales', 'amount')."""
    body = column_id.split(":", 1)[1]
    table, _, rest = body.partition("[")
    return table, rest[:-1]


def needed_fields(model: dict, deps: dict) -> tuple[set, set]:
    """(tables, columns as (table, column)) the in-scope measures and the visuals need."""
    items = deps["items"]
    used = [items[m] for m in deps["in_scope_measures"] if m in items]
    used += [v for k, v in items.items() if k.startswith("visual:")]
    columns = {split_id(c) for c in deps["in_scope_columns"]} | {split_id(c) for i in used for c in i["columns"]}
    tables = {t for t, _ in columns} | {t for i in used for t in i.get("tables", [])}
    for rel in model["relationships"]:  # join columns between needed tables
        if rel["from_table"] in tables and rel["to_table"] in tables:
            columns |= {(rel["from_table"], rel["from_column"]), (rel["to_table"], rel["to_column"])}
    return tables, columns


def table_sources(model: dict, config: dict, tables: set) -> dict:
    """{model table: {"snowflake": "DB.SCHEMA.TABLE" | None, "source": "m" | "config" | "none", "reason"}}."""
    mapping = config.get("source_mapping", {})
    out = {}
    for table in model["tables"]:
        name = table["name"]
        if name not in tables:
            continue
        if f"table:{name}" in mapping:
            out[name] = {"snowflake": mapping[f"table:{name}"].upper(), "source": "config", "reason": None}
            continue
        objects = {".".join(p["m"]["snowflake_object"][k] for k in ("database", "schema", "table")).upper()
                   for p in table.get("partitions", []) if (p.get("m") or {}).get("snowflake_object")}
        if len(objects) == 1:
            out[name] = {"snowflake": objects.pop(), "source": "m", "reason": None}
        else:
            reason = ("partitions read several Snowflake tables" if objects
                      else "source is not a Snowflake table; map it in migration_config.yaml source_mapping")
            out[name] = {"snowflake": None, "source": "none", "reason": reason}
    return out


def read_metadata_csv(path: Path) -> dict:
    """INFORMATION_SCHEMA.COLUMNS export -> {"DB.SCHEMA.TABLE": {COLUMN: TYPE}}."""
    with path.open(encoding="utf-8", newline="") as f:
        return rows_to_metadata(list(csv.DictReader(f)))


def rows_to_metadata(rows: list[dict]) -> dict:
    out: dict = {}
    for row in rows:
        row = {str(k).upper(): v for k, v in row.items()}
        fqn = f"{row['TABLE_CATALOG']}.{row['TABLE_SCHEMA']}.{row['TABLE_NAME']}".upper()
        out.setdefault(fqn, {})[str(row["COLUMN_NAME"])] = str(row.get("DATA_TYPE") or "").upper()
    return out


def fetch_metadata(sf: dict, fqns: list[str], run=subprocess.run) -> dict:
    """Read INFORMATION_SCHEMA.COLUMNS with the Snowflake CLI, one query per database + schema."""
    if run is subprocess.run and shutil.which("snow") is None:
        raise RuntimeError("Snowflake CLI (snow) not found on PATH")
    groups: dict = {}
    for fqn in fqns:
        if not is_sf_name(fqn, 3):  # names go into the query text, so only plain identifiers
            raise RuntimeError(f"cannot query metadata for '{fqn}': not a plain DATABASE.SCHEMA.TABLE name")
        db, schema, table = fqn.split(".")
        groups.setdefault((db, schema), []).append(table)
    rows = []
    for (db, schema), tables in sorted(groups.items()):
        names = ", ".join(f"'{t}'" for t in sorted(tables))
        query = (f"SELECT TABLE_CATALOG, TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE "
                 f"FROM {db}.INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = '{schema}' AND TABLE_NAME IN ({names})")
        done = run(["snow", "sql", "--connection", sf["connection"], "--format", "json", "-q", query],
                   capture_output=True, text=True, timeout=SNOW_TIMEOUT_S)
        if done.returncode != 0:
            raise RuntimeError(f"metadata query failed: {(done.stderr or '').strip()[:300]}")
        data = json.loads(done.stdout or "[]")
        if data and isinstance(data[0], list):  # one list per statement
            data = [r for part in data for r in part]
        rows += data
    return rows_to_metadata(rows)


def get_metadata(folder: Path, policy: dict, fqns: list[str], run) -> tuple[dict | None, str, str | None]:
    """(metadata or None, source, error)."""
    if policy["max_data_mode"] == "real":
        try:
            return fetch_metadata(policy["snowflake"], fqns, run), "snowflake", None
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            return None, "snowflake", str(exc)
    csv_path = folder / "input" / "snowflake_columns.csv"
    if csv_path.is_file():
        try:
            return read_metadata_csv(csv_path), "input_file", None
        except (KeyError, csv.Error) as exc:
            return None, "input_file", f"input/snowflake_columns.csv is not a COLUMNS export: missing {exc}"
    return None, "none", None


def check_column(table: dict, source: dict, column: str, metadata: dict | None, allowed: set | None) -> dict:
    """Status of one needed column."""
    col = next((c for c in table["columns"] if c["name"] == column), None)
    entry = {"table": table["name"], "column": column, "snowflake_table": source["snowflake"],
             "snowflake_column": None, "status": "ok", "reason": None}
    if col is None:
        return {**entry, "status": "missing_column", "reason": "not a column of the model table"}
    if col.get("is_calculated"):
        return {**entry, "status": "calculated", "reason": "DAX calculated column: built in SQL during translation"}
    if source["snowflake"] is None:
        return {**entry, "status": "no_source", "reason": source["reason"]}
    if allowed is not None and source["snowflake"] not in allowed:
        return {**entry, "status": "not_allowed", "reason": "table is not in policy snowflake.read_tables"}
    wanted = str(col.get("source_column") or column)
    if metadata is None:
        return {**entry, "snowflake_column": wanted, "status": "unverified", "reason": "no Snowflake metadata"}
    sf_columns = metadata.get(source["snowflake"])
    if sf_columns is None:
        return {**entry, "status": "missing_table", "reason": f"{source['snowflake']} not found in Snowflake"}
    match = next((c for c in sorted(sf_columns) if c.upper() == wanted.upper()), None)
    if match is None:
        return {**entry, "status": "missing_column", "reason": f"{wanted} not found in {source['snowflake']}"}
    entry["snowflake_column"] = match
    family = TYPE_FAMILIES.get(str(col.get("data_type")).lower())
    if family and sf_columns[match] and sf_columns[match] not in family:
        entry["reason"] = f"type warning: Power BI {col['data_type']} vs Snowflake {sf_columns[match]}"
    return entry


REAL_SOURCES_HEADER = """\
-- Real-mode sources: Power BI table and column names -> Snowflake objects. Generated by check-fields
-- from parsed/field_map.json; do not edit. data_layer.py puts these in a WITH clause in front of every
-- generated query in real mode, so the queries and pages stay exactly as in synthetic mode.
"""


def write_real_sources(path: Path, result: dict | None, tables: set) -> None:
    """One CTE per needed table: `sales AS (SELECT "AMOUNT" AS amount, ... FROM SALES_DB.MART.SALES)`.

    The CTE and column names use the query builder's ident(), so they resolve exactly like the names in the
    generated SQL (bare names are upper-cased by Snowflake on both sides). Snowflake column names found in the
    metadata are quoted, to match them exactly. A failed check removes the file: no stale mapping survives.
    """
    from pbimig.dax_rules.to_sql import ident, quoted

    if result is None:
        path.unlink(missing_ok=True)
        return
    ctes = []
    for table in sorted(tables):
        source = result["tables"][table]["snowflake"]
        cols = sorted((c for c in result["columns"].values()
                       if c["table"] == table and c["status"] in ("ok", "unverified")), key=lambda c: c["column"])
        select = ", ".join(f"{quoted(c['snowflake_column']) if c['status'] == 'ok' else ident(c['snowflake_column'])}"
                           f" AS {ident(c['column'])}" for c in cols) or "1 AS _pbimig_row"
        ctes.append(f"{ident(table)} AS (SELECT {select} FROM {source})")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REAL_SOURCES_HEADER + ",\n".join(ctes) + "\n", encoding="utf-8", newline="\n")


def run_check_fields(folder: Path, run=subprocess.run) -> dict:
    parsed = folder / "parsed"
    model, deps = read_json(parsed / "model.json"), read_json(parsed / "dependencies.json")
    policy, config = load_yaml(folder / "policy.yaml"), load_yaml(folder / "input" / "migration_config.yaml")
    problems = validate_policy(policy) + validate_config(config)
    if problems:
        raise InputError("; ".join(problems))
    tables, columns = needed_fields(model, deps)
    sources = table_sources(model, config, tables)
    real = policy["max_data_mode"] == "real"
    allowed = {t.upper() for t in policy["snowflake"]["read_tables"]} if real else None
    fqns = sorted({s["snowflake"] for s in sources.values() if s["snowflake"] and (allowed is None
                                                                                   or s["snowflake"] in allowed)})
    metadata, meta_source, meta_error = get_metadata(folder, policy, fqns, run)
    by_name = {t["name"]: t for t in model["tables"]}
    result_columns = {}
    for table, column in sorted(columns):
        if table not in by_name:
            result_columns[f"column:{table}[{column}]"] = {"table": table, "column": column, "status": "missing_table",
                                                         "reason": "not a table of the model", "snowflake_table": None,
                                                         "snowflake_column": None}
            continue
        result_columns[f"column:{table}[{column}]"] = check_column(by_name[table], sources[table], column,
                                                                   metadata, allowed)
    statuses = [c["status"] for c in result_columns.values()]
    failed = [f"{cid}: {c['status']} ({c['reason']})" for cid, c in result_columns.items() if c["status"] in FAILING]
    if meta_error:
        failed.insert(0, f"metadata: {meta_error}")
    if real and "unverified" in statuses and not meta_error:
        failed.append("real mode needs Snowflake metadata for every column")
    result = {"passed": not failed, "problems": failed, "metadata_source": meta_source, "tables": sources,
              "columns": result_columns, "summary": {s: statuses.count(s) for s in sorted(set(statuses))}}
    write_json(parsed / "snowflake_columns.json", {"source": meta_source, "tables": metadata or {}})
    write_json(parsed / "field_map.json", result)
    write_real_sources(folder / "output" / "app" / "real_sources.sql", result if result["passed"] else None, tables)
    log.info("check-fields %s: %s (metadata: %s)", "passed" if result["passed"] else "FAILED",
             result["summary"], meta_source)
    for problem in failed:
        log.error("check-fields: %s", problem)
    return result
