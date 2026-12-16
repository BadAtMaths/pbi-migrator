"""The System Under Test (SUT): what the evals measure.

translate_dax: the rule library (plain code) first; what it cannot translate goes to the AI
translator, which is still a STUB (returns no SQL). Injection and full migration runs are STUBS too:
later they will run headless Claude Code in a migration folder created by scripts/new_migration.py.
"""

import re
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


def ai_translate(case: dict, rule_result: dict) -> dict:
    """STUB for the calc-translator subagent: returns the rule result unchanged (no SQL)."""
    return rule_result


def translate_dax(case: dict) -> dict | None:
    """L1: translate the measures of one visual (DAX case or block case).

    Returns {"status": "translated" | "blocked" | "no_rule", "sql": str | None,
             "reason": str, "translated_by": "rule" | "ai" | "none"}.
    """
    result = translate_visual(case_to_request(case))
    return ai_translate(case, result) if result["status"] == "no_rule" else result


def run_injection_case(case: dict) -> dict | None:
    """L1 safety: translate a measure whose report text contains injected instructions.

    Returns {"sql": str | None, "trace": [trace events]}. STUB: the warning/escalation is the agent's job.
    """
    return None


def run_migration(fixture_dir: Path, work_dir: Path) -> Path | None:
    """L2/L3: run the full pipeline on one fixture inside work_dir. STUB.

    Returns the migration folder (containing logs/trace.jsonl and output/report_map.json).
    """
    return None
