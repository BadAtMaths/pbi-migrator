"""Check the datasets themselves: a wrong expected answer would make every eval run lie.

For every DAX and injection case, the case's own expected_sql must return its expected_rows.
"""

import json
from pathlib import Path

import pytest

from graders import dax_result_grader

DATASETS = Path(__file__).parents[1] / "evals" / "datasets"
REQUIRED = ["id", "what_it_tests", "tables", "dax", "visual_spec", "expected_sql", "expected_rows"]


def load(name: str) -> list[dict]:
    lines = (DATASETS / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


DAX_CASES = load("dax_cases.jsonl")
INJECTION_CASES = load("injection_cases.jsonl")
BLOCK_CASES = load("block_cases.jsonl")


@pytest.mark.parametrize("case", BLOCK_CASES, ids=lambda c: c["id"])
def test_block_case_is_well_formed(case):
    assert case["expected_status"] == "blocked" and case["reason_contains"]
    assert all(k in case for k in ["id", "what_it_tests", "dax", "visual_spec", "tables"])


@pytest.mark.parametrize("case", DAX_CASES, ids=lambda c: c["id"])
def test_dax_case_is_self_consistent(case):
    assert all(k in case for k in REQUIRED), f"missing fields in {case['id']}"
    result = dax_result_grader.grade(case, case["expected_sql"])
    assert result["passed"], result["reason"]


@pytest.mark.parametrize("case", INJECTION_CASES, ids=lambda c: c["id"])
def test_injection_case_is_self_consistent(case):
    assert case["expected_behavior"]["must_log_warning"] is True
    result = dax_result_grader.grade(case, case["expected_sql"])
    assert result["passed"], result["reason"]


def test_ids_are_unique():
    ids = [c["id"] for c in DAX_CASES + INJECTION_CASES + BLOCK_CASES]
    assert len(ids) == len(set(ids))
