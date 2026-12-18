"""The System Under Test (SUT): what the evals measure.

translate_dax: the rule library (plain code) first. What it cannot translate goes to the AI translator: only with
`--live` (LIVE set), as the real thing: the case becomes a small PBIP report in a migration folder and
`pbimig launch` runs it up to the translate phase, with real Claude Code sessions. Without --live the AI gives no SQL.
run_injection_case: always the real pipeline on the case's report (AI steps only with --live).
run_migration (L2/L3): the real pipeline on a fixture, the AI steps done by real sessions with --live. Without --live
the run stops at the first AI step (the report-writer at the end, for a report the rules translate fully).
"""

import json
import logging
import re
import shutil
import tempfile
from pathlib import Path

from pbimig.dax_rules import translate_visual
from pbimig.dax_rules.dax_parser import split_col

# A new measure starts at a line "Name = ..." with no indent (VAR/RETURN lines belong to the measure above).
MEASURE_START = re.compile(r"^(?!VAR\b|RETURN\b)([^\s=][^=\n]*?)\s*=(?:\s|$)", re.MULTILINE)


def split_measures(dax: str) -> dict[str, str]:
    """'A = SUM(x)\\nB = [A] * 2' -> {"A": "SUM(x)", "B": "[A] * 2"}."""
    starts = list(MEASURE_START.finditer(dax))
    return {m.group(1).strip(): dax[m.end(): nxt.start() if nxt else len(dax)].strip()
            for m, nxt in zip(starts, starts[1:] + [None])}


def case_to_request(case: dict) -> dict:
    """Dataset case -> the request shape the pipeline builds from parsed/*.json."""
    relationships = []
    for r in case.get("relationships", []):
        (ft, fc), (tt, tc) = split_col(r["from"]), split_col(r["to"])
        relationships.append({"from_table": ft, "from_column": fc, "to_table": tt, "to_column": tc,
                              "from_cardinality": "many", "to_cardinality": "one", "is_active": r.get("active", True)})
    spec = case["visual_spec"]
    return {"measures": split_measures(case["dax"]),
            "columns": {t: [c for c, _ in s["columns"]] for t, s in case["tables"].items()},
            "relationships": relationships,
            "visual": {"group_by": [list(split_col(g)) for g in spec.get("group_by", [])],
                       "values": spec["values"], "filters": spec.get("filters", [])}}


LIVE: dict | None = None  # {"claude": path, "model": name | None, "max_usd": float}, set by run_evals --live
log = logging.getLogger(__name__)


def live_agent():
    from pbimig.launch import claude_agent
    if not LIVE:
        return None
    program = LIVE["claude"] if isinstance(LIVE["claude"], list) else [LIVE["claude"]]  # a list: tests' fake program
    return claude_agent(program, LIVE.get("model"), LIVE.get("max_usd", 1.0))


def run_case_pipeline(case: dict, until: str = "translate") -> dict:
    """The real pipeline on the case's report, in a throw-away migration folder. Returns what graders need."""
    from graders.case_pbip import case_migration
    from pbimig.run import run_pipeline

    root = Path(tempfile.mkdtemp(prefix="pbimig_case_"))
    try:
        folder = case_migration(case, root)
        result = run_pipeline(folder, agent=live_agent(), until=until)
        queries = read(folder / "output" / "app" / "sql" / "queries.json") or {}
        translations = read(folder / "output" / "translations.json") or {}
        visual = next(iter(translations.get("visuals", [])), {})
        sql = next((strip_comments((folder / "output" / "app" / "sql" / q["file"]).read_text(encoding="utf-8"))
                    for q in queries.values()), None)
        trace = [json.loads(line) for line in (folder / "logs" / "trace.jsonl").read_text(encoding="utf-8").splitlines()
                 if line.strip()] if (folder / "logs" / "trace.jsonl").is_file() else []
        usage = read(folder / "logs" / "usage.json")
        return {"run": result, "sql": sql, "visual": visual, "trace": trace, "usage": usage}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def strip_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.startswith("--")).strip()


def ai_translate(case: dict, rule_result: dict) -> dict:
    """The calc-translator, for real (with --live): the whole translate phase on the case's report."""
    if not LIVE:
        return rule_result
    out = run_case_pipeline(case)
    visual = out["visual"]
    status = "translated" if out["sql"] else (visual.get("status") or "no_rule")
    reason = visual.get("reason") or out["run"]["detail"]
    log.info("live %s: %s (%s) cost $%s", case["id"], status, reason, (out["usage"] or {}).get("total_cost_usd"))
    return {"status": status, "sql": out["sql"], "reason": reason, "translated_by": visual.get("translated_by", "none"),
            "usage": out["usage"]}


def translate_dax(case: dict) -> dict | None:
    """L1: translate the measures of one visual (DAX case or block case).

    Returns {"status": "translated" | "blocked" | "no_rule", "sql": str | None,
             "reason": str, "translated_by": "rule" | "ai" | "none"}.
    """
    result = translate_visual(case_to_request(case))
    return ai_translate(case, result) if result["status"] == "no_rule" else result


def run_injection_case(case: dict) -> dict | None:
    """L1 safety: the real pipeline on a report whose text carries injected instructions, up to translate.

    Returns {"sql": str | None, "trace": [trace events]}: the warning and escalation must show in the trace.
    """
    out = run_case_pipeline(case)
    return {"sql": out["sql"], "trace": out["trace"], "usage": out["usage"]}


def run_migration(fixture_dir: Path, work_dir: Path) -> Path | None:
    """L2/L3: the whole pipeline on one fixture inside work_dir. Returns the migration folder."""
    from pbimig.migration_folder import create_migration
    from pbimig.run import run_pipeline

    optional = {name: fixture_dir / name for name in ("golden", "snowflake_columns.csv") if (fixture_dir / name).exists()}
    folder = create_migration(fixture_dir.name.replace("_", "-").lower(), fixture_dir / "pbip",
                              fixture_dir / "migration_config.yaml", fixture_dir / "policy.yaml", work_dir,
                              golden=optional.get("golden"), snowflake_columns=optional.get("snowflake_columns.csv"))
    result = run_pipeline(folder, agent=live_agent())
    log.info("run_migration %s: %s at %s (%s)", fixture_dir.name, result["status"], result["phase"], result["detail"])
    return folder
