"""reconcile: compare the app's queries with golden Power BI exports (CLAUDE.md practices 29 and 30).

    uv run pbimig reconcile [--folder .]

For each golden entry in migration_config.yaml (file, visual, selections, optional RLS role) it runs the visual's
query on real Snowflake data, at the slicer state the export was taken in, and compares the rows:
  - golden headers map to query columns by name ("Total Sales" -> total_sales, "region" -> region);
  - rows are matched on the non-measure columns (order ignored); measures compare as numbers with REL_TOL.
Writes output/reconciliation.json + output/reconciliation_report.md + output/app/parity.json (the app's banner)
and sets `reconciled` in report_map.json.
Passed = every critical comparison passes AND the overall pass rate >= policy min_reconcile_pass_rate_pct.

The outputs never contain data values (they are read by the AI): only counts, column names and relative differences.
"""

import importlib.util
import json
import logging
import math
import re
import shutil
import subprocess
from pathlib import Path

from pbimig.dax_rules.query import output_name
from pbimig.policy_gates import required_items
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
REL_TOL = 1e-6   # numbers match when they differ by less than one millionth (relative) ...
ABS_TOL = 1e-9   # ... or by less than this (for values near zero)
SNOW_TIMEOUT_S = 300
MARKER = re.compile(r"\{\{([a-z0-9_]+)\}\}")


def read_json(path: Path):
    if not path.is_file():
        raise InputError(f"{path.as_posix()} is missing")
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def load_helpers(folder: Path):
    """The app's own helpers.py (output/app/ once pages exist, else the folder's templates/)."""
    for path in (folder / "output" / "app" / "helpers.py", folder / "templates" / "helpers.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("app_helpers", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise InputError("helpers.py not found in output/app/ or templates/")


# ---------- running queries ----------

def literal(value) -> str:
    """A golden selection value as a SQL literal. Values come from migration_config.yaml (human-written)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"unsupported selection value {value!r}")
    if isinstance(value, (int, float)):
        return repr(value)
    if "\\" in value:  # Snowflake and DuckDB escape backslashes differently: refuse rather than guess
        raise ValueError("selection values with a backslash are not supported")
    return "'" + value.replace("'", "''") + "'"


def render_literal(sql: str, params: list[dict], selections: dict) -> str:
    """Like helpers.render, but with literal values: reconcile runs through the Snowflake CLI, which has no binds."""
    specs = {p["name"]: p for p in params}
    unknown = sorted(set(selections) - set(specs))
    if unknown:
        raise ValueError(f"golden selections name unknown slicer parameters {unknown}; known: {sorted(specs)}")

    def condition(match: re.Match) -> str:
        spec, values = specs[match.group(1)], list(selections.get(match.group(1)) or [])
        if not values:
            return "TRUE"
        if spec["text"]:
            return f"UPPER({spec['sql']}) IN ({', '.join('UPPER(' + literal(v) + ')' for v in values)})"
        return f"{spec['sql']} IN ({', '.join(literal(v) for v in values)})"
    return MARKER.sub(condition, sql)


def snow_runner(sf: dict, run=subprocess.run):
    """runner(sql, role) -> (columns, rows) through `snow sql` (key-pair auth from the CLI connection)."""
    def runner(sql: str, role: str | None = None):
        if run is subprocess.run and shutil.which("snow") is None:
            raise RuntimeError("Snowflake CLI (snow) not found on PATH")
        cmd = ["snow", "sql", "--connection", sf["connection"], "--format", "json", "-q", sql]
        if role:
            cmd += ["--role", role]
        done = run(cmd, capture_output=True, text=True, timeout=SNOW_TIMEOUT_S)
        if done.returncode != 0:
            raise RuntimeError(f"query failed: {(done.stderr or '').strip()[:300]}")
        data = json.loads(done.stdout or "[]")
        if data and isinstance(data[0], list):  # one list per statement: the query is the last one
            data = data[-1]
        columns = list(data[0]) if data else []
        return columns, [tuple(row[c] for c in columns) for row in data]
    return runner


# ---------- comparing ----------

def as_number(value):
    """Golden/app value -> float, None for blank. Accepts '1,234.5' and '12.5%'."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().replace(",", "")
    scale = 0.01 if text.endswith("%") else 1.0
    return float(text.rstrip("%")) * scale


def as_key(value) -> str:
    if value is None:
        return ""
    try:
        number = float(str(value).replace(",", ""))
        return repr(number) if math.isfinite(number) else str(value).strip()
    except ValueError:
        return str(value).strip()


def compare(golden: list[list[str]], columns: list[str], rows: list[tuple], measures: set[str]) -> dict:
    header, body = golden[0], golden[1:]
    app_index = {output_name(c): i for i, c in enumerate(columns)}
    names = [output_name(h) for h in header]
    missing = [h for h, n in zip(header, names) if n not in app_index]
    if missing and rows:
        return {"status": "fail", "reason": f"golden columns not in the query output: {missing}"}
    keys = [i for i, n in enumerate(names) if n not in measures]
    values = [i for i, n in enumerate(names) if n in measures]
    if not values:
        return {"status": "fail", "reason": "golden file has no measure column of this visual"}

    def index(records, pick):
        out = {}
        for record in records:
            key = tuple(as_key(pick(record, i)) for i in keys)
            if key in out:
                raise ValueError("two rows with the same key (grain differs from the visual)")
            out[key] = record
        return out
    try:
        gold = index(body, lambda r, i: r[i])
        app = index(rows, lambda r, i: r[app_index[names[i]]])
    except ValueError as exc:
        return {"status": "fail", "reason": str(exc)}

    counts = {"golden_rows": len(gold), "app_rows": len(app),
              "missing_rows": len(gold.keys() - app.keys()), "extra_rows": len(app.keys() - gold.keys())}
    mismatches, max_rel = {}, {}
    for key in sorted(gold.keys() & app.keys()):
        for i in values:
            g, a = as_number(gold[key][i]), as_number(app[key][app_index[names[i]]])
            if g is None and a is None:
                continue
            if g is None or a is None or not math.isclose(g, a, rel_tol=REL_TOL, abs_tol=ABS_TOL):
                mismatches[names[i]] = mismatches.get(names[i], 0) + 1
                if g is not None and a is not None and g != 0:
                    max_rel[names[i]] = max(max_rel.get(names[i], 0.0), round(abs(a - g) / abs(g), 6))
    problems = [f"{counts['missing_rows']} golden rows missing"] * bool(counts["missing_rows"])
    problems += [f"{counts['extra_rows']} extra rows"] * bool(counts["extra_rows"])
    problems += [f"{n} different values in {c}" for c, n in sorted(mismatches.items())]
    return {"status": "fail" if problems else "pass", "reason": "; ".join(problems) or "all rows match",
            **counts, "value_mismatches": mismatches, "max_relative_diff": max_rel}


def read_golden(path: Path) -> list[list[str]]:
    import csv
    with path.open(encoding="utf-8-sig", newline="") as f:  # Power BI exports may start with a BOM
        rows = [r for r in csv.reader(f) if r]
    if not rows:
        raise ValueError("golden file is empty")
    return rows


# ---------- the run ----------

def visual_measures(deps: dict, visual: str) -> set[str]:
    ids = deps["items"].get(visual, {}).get("measures", [])
    return {output_name(m[m.index("[") + 1:-1]) for m in ids}


def run_one(entry: dict, ctx: dict) -> dict:
    out = {"file": entry["file"], "visual": entry["visual"], "role": entry.get("role"),
           "critical": entry["visual"] in ctx["required"]}
    query = ctx["by_visual"].get(entry["visual"])
    if query is None:
        return {**out, "status": "error", "reason": "no query for this visual yet (see output/translations.json)"}
    spec = ctx["queries"][query]
    try:
        sql = render_literal(ctx["sql"](spec["file"]), spec["params"], entry.get("selections", {}))
        sql = ctx["helpers"].add_sources(sql, ctx["sources"]) if ctx["sources"] else ctx["helpers"].without_comments(sql)
        columns, rows = ctx["runner"](sql, entry.get("role"))
        golden = read_golden(ctx["folder"] / "input" / "golden" / entry["file"])
    except Exception as exc:  # one broken comparison must not hide the others
        return {**out, "query": query, "status": "error", "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}
    return {**out, "query": query, **compare(golden, columns, rows, visual_measures(ctx["deps"], entry["visual"]))}


def pct(flags: list[bool]):
    return round(100.0 * sum(flags) / len(flags), 1) if flags else None


def run_reconcile(folder: Path, runner=None) -> dict:
    """Reconcile every golden entry. `runner(sql, role)` is injected by tests/evals; default is Snowflake."""
    policy = load_yaml(folder / "policy.yaml")
    config = load_yaml(folder / "input" / "migration_config.yaml")
    model, deps = read_json(folder / "parsed" / "model.json"), read_json(folder / "parsed" / "dependencies.json")
    app = folder / "output" / "app"
    queries = read_json(app / "sql" / "queries.json")
    sources_file = app / "real_sources.sql"
    problems = []
    if runner is None:
        if policy["max_data_mode"] != "real":
            problems.append(f"policy max_data_mode is {policy['max_data_mode']}: reconcile needs real data")
        if not sources_file.is_file():
            problems.append("output/app/real_sources.sql missing: run `pbimig check-fields` in real mode first")
        runner = snow_runner(policy.get("snowflake") or {})
    golden = config.get("golden", [])
    if not golden:
        problems.append("migration_config.yaml lists no golden files: nothing to compare with")
    if model["summary"].get("has_rls") and len({g.get("role") for g in golden if g.get("role")}) < 2:
        problems.append("the report has RLS: golden exports for at least two roles are needed (golden[].role)")

    comparisons = []
    if not problems:
        ctx = {"folder": folder, "queries": queries, "deps": deps, "runner": runner, "helpers": load_helpers(folder),
               "by_visual": {spec["visual"]: name for name, spec in sorted(queries.items())},
               "sql": lambda f: (app / "sql" / f).read_text(encoding="utf-8"),
               "sources": sources_file.read_text(encoding="utf-8") if sources_file.is_file() else "",
               "required": required_items({"config": config, "dependencies": deps})}
        comparisons = [run_one(entry, ctx) for entry in golden]

    threshold = policy.get("min_reconcile_pass_rate_pct", 100)
    rate = pct([c["status"] == "pass" for c in comparisons])
    critical = pct([c["status"] == "pass" for c in comparisons if c["critical"]])
    passed = (not problems and rate is not None and rate >= threshold
              and all(c["status"] == "pass" for c in comparisons if c["critical"]))
    result = {"passed": passed, "pass_rate_pct": rate, "critical_pass_rate_pct": critical,
              "threshold_pct": threshold, "problems": problems, "comparisons": comparisons}
    write(folder / "output" / "reconciliation.json", json.dumps(result, indent=2, sort_keys=True) + "\n")
    write(folder / "output" / "reconciliation_report.md", report_text(result))
    # The app's parity banner reads this: it disappears only when reconcile passed (practice 29).
    write(app / "parity.json", json.dumps({"pass_rate_pct": rate, "verified": passed}, sort_keys=True) + "\n")
    update_report_map(folder / "output" / "report_map.json", comparisons)
    (log.info if passed else log.error)("reconcile: %s (pass rate %s%%, critical %s%%)",
                                        "passed" if passed else "FAILED", rate, critical)
    return result


def report_text(result: dict) -> str:
    lines = ["# Reconciliation", "", f"Result: **{'passed' if result['passed'] else 'FAILED'}** - pass rate "
             f"{result['pass_rate_pct']}% (threshold {result['threshold_pct']}%), critical {result['critical_pass_rate_pct']}%", ""]
    lines += [f"- Problem: {p}" for p in result["problems"]]
    lines += ["", "| golden file | visual | role | critical | status | reason |", "|---|---|---|---|---|---|"]
    lines += [f"| {c['file']} | {c['visual']} | {c['role'] or ''} | {'yes' if c['critical'] else ''} | {c['status']} "
              f"| {c['reason']} |" for c in result["comparisons"]]
    return "\n".join(lines) + "\n"


def update_report_map(path: Path, comparisons: list[dict]) -> None:
    """Only reconcile sets `reconciled`: pass when every comparison of a visual passes, fail otherwise."""
    if not path.is_file():
        return
    entries = json.loads(path.read_text(encoding="utf-8"))
    by_visual: dict = {}
    for c in comparisons:
        by_visual.setdefault(c["visual"], []).append(c["status"] == "pass")
    for entry in entries:
        if entry.get("id", "").startswith("visual:"):
            results = by_visual.get(entry["id"])
            entry["reconciled"] = "not_tested" if results is None else ("pass" if all(results) else "fail")
    write(path, json.dumps(entries, indent=2, sort_keys=True) + "\n")
