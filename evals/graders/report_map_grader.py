"""Validate output/report_map.json against the field rules in runtime/CLAUDE.md (eval level L3).

report_map.json is a JSON list of entries, one per element (measure, visual, slicer, ...).
"""

import json
from collections import Counter
from pathlib import Path

STATUSES = {"implemented", "partial", "blocked", "out_of_scope"}
TRANSLATED_BY = {"rule", "ai", "none"}
RECONCILED = {"pass", "fail", "not_tested", "n/a"}
REQUIRED_KEYS = ["id", "type", "status", "reason", "translated_by", "reconciled"]


def check_entry(entry: dict, known_ids: set[str] | None) -> list[str]:
    eid = entry.get("id", "<no id>")
    problems = [f"{eid}: missing key {k!r}" for k in REQUIRED_KEYS if k not in entry]
    status = entry.get("status")
    if status not in STATUSES:
        problems.append(f"{eid}: status {status!r} not allowed")
    if status != "implemented" and not entry.get("reason"):
        problems.append(f"{eid}: reason is required when status is {status!r}")
    if entry.get("translated_by") not in TRANSLATED_BY:
        problems.append(f"{eid}: translated_by {entry.get('translated_by')!r} not allowed")
    if status in ("blocked", "out_of_scope") and entry.get("translated_by") != "none":
        problems.append(f"{eid}: {status} items must have translated_by 'none'")
    if entry.get("reconciled") not in RECONCILED:
        problems.append(f"{eid}: reconciled {entry.get('reconciled')!r} not allowed")
    if list(entry) != sorted(entry):
        problems.append(f"{eid}: keys are not sorted")
    if known_ids is not None and eid not in known_ids:
        problems.append(f"{eid}: id not found in parsed/*.json (invented?)")
    return problems


def grade_entries(entries, known_ids: set[str] | None = None) -> dict:
    """Check every entry, plus: ids unique and entries ordered by id."""
    if not isinstance(entries, list):
        return {"passed": False, "reason": "report_map.json must be a JSON list", "problems": ["not a list"]}
    problems = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append(f"entry is not an object: {entry!r}"[:120])
            continue
        problems += check_entry(entry, known_ids)
    ids = [e.get("id") for e in entries if isinstance(e, dict)]
    dupes = [i for i, n in Counter(ids).items() if n > 1]
    if dupes:
        problems.append(f"duplicate ids: {sorted(map(str, dupes))}")
    if ids != sorted(ids, key=str):
        problems.append("entries are not ordered by id")
    return {"passed": not problems, "reason": "; ".join(problems) or "report_map OK", "problems": problems}


def grade(path: Path | None, known_ids: set[str] | None = None) -> dict:
    if path is None or not Path(path).exists():
        return {"passed": False, "reason": "no report_map.json produced", "problems": ["no report_map"]}
    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"passed": False, "reason": f"invalid JSON: {exc}", "problems": ["invalid JSON"]}
    return grade_entries(entries, known_ids)


def status_agreement(entries: list[dict], expected_statuses: dict[str, str]) -> float:
    """Share (0-1) of expected items whose status matches. Used to compare with fixture expected.yaml."""
    if not expected_statuses:
        return 1.0
    actual = {e.get("id"): e.get("status") for e in entries if isinstance(e, dict)}
    hits = sum(1 for item, status in expected_statuses.items() if actual.get(item) == status)
    return hits / len(expected_statuses)
