import json
from pathlib import Path

from graders import report_map_grader

EXAMPLES = Path(__file__).parents[1] / "evals" / "datasets" / "examples"


def test_valid_report_map_passes():
    result = report_map_grader.grade(EXAMPLES / "report_map_valid.json")
    assert result["passed"], result["problems"]


def test_broken_report_map_fails_for_each_planted_problem():
    problems = " | ".join(report_map_grader.grade(EXAMPLES / "report_map_broken.json")["problems"])
    assert "visual:9c01: reason is required" in problems
    assert "blocked items must have translated_by 'none'" in problems
    assert "status 'done' not allowed" in problems
    assert "reconciled 'yes' not allowed" in problems
    assert "translated_by 'copilot' not allowed" in problems
    assert "measure:margin_pct: missing key 'reason'" in problems
    assert "keys are not sorted" in problems
    assert "not ordered by id" in problems


def test_invented_id_is_caught():
    entries = json.loads((EXAMPLES / "report_map_valid.json").read_text(encoding="utf-8"))
    known = {e["id"] for e in entries} - {"visual:9c01"}
    result = report_map_grader.grade_entries(entries, known_ids=known)
    assert not result["passed"]
    assert "invented" in result["reason"]


def test_status_agreement():
    entries = [{"id": "a", "status": "implemented"}, {"id": "b", "status": "partial"}]
    assert report_map_grader.status_agreement(entries, {"a": "implemented", "b": "blocked"}) == 0.5
