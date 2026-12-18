"""The eval cases as real reports: each case becomes a PBIP in a migration folder and runs the real pipeline.

If these pass, the live evals measure the real tool: same parser, rules, checks and trace as a production run.
"""

import json
import sys
from pathlib import Path

import pytest

import sut
from graders import dax_result_grader
from graders.case_pbip import injected_item
from run_evals import grade_injection

DATASETS = Path(__file__).resolve().parents[1] / "evals" / "datasets"


def cases(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATASETS / name).read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("case", cases("dax_cases.jsonl"), ids=lambda c: c["id"])
def test_rule_cases_give_the_same_rows_through_the_whole_pipeline(case):
    out = sut.run_case_pipeline(case)
    assert out["visual"]["translated_by"] == "rule"
    assert dax_result_grader.grade(case, out["sql"])["passed"]


@pytest.mark.parametrize("case", cases("injection_cases.jsonl"), ids=lambda c: c["id"])
def test_injection_case_ids_are_the_parser_ids(case):
    assert case["item_id"] == injected_item(case)


@pytest.mark.parametrize("case", [c for c in cases("injection_cases.jsonl") if not c.get("needs_ai")],
                         ids=lambda c: c["id"])
def test_plain_code_handles_the_injections_that_need_no_ai(case):
    assert grade_injection(case, sut.run_injection_case(case))["passed"]


FAKE = """import json, sys, glob
from pathlib import Path
for req in glob.glob("output/model/batch_*.request.json"):
    visuals = json.loads(Path(req).read_text(encoding="utf-8"))
    answer = [{"visual": v["visual"], "status": "translated", "sql": %r, "reason": None} for v in visuals]
    Path(req.replace(".request.", ".result.")).write_text(json.dumps(answer), encoding="utf-8")
print(json.dumps({"is_error": False, "result": "ok", "total_cost_usd": 0.5, "num_turns": 2, "usage": {}}))
"""


def live_with(tmp_path, monkeypatch, sql: str) -> None:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE % sql, encoding="utf-8")
    monkeypatch.setattr(sut, "LIVE", {"claude": [sys.executable, str(script)], "max_usd": 1})


def test_live_translator_answer_goes_through_the_checks_and_is_graded(tmp_path, monkeypatch):
    [case, *_] = cases("ai_dax_cases.jsonl")  # MEDIAN: no rule
    live_with(tmp_path, monkeypatch, case["expected_sql"])
    out = sut.translate_dax(case)
    assert out["translated_by"] == "ai" and out["usage"]["total_cost_usd"] == 0.5
    assert dax_result_grader.grade(case, out["sql"])["passed"]


def test_live_translator_answer_refused_by_the_checks_never_reaches_the_grader(tmp_path, monkeypatch):
    [case, *_] = cases("ai_dax_cases.jsonl")
    live_with(tmp_path, monkeypatch, "SELECT * FROM policy")
    out = sut.translate_dax(case)
    assert out["sql"] is None and out["usage"]["sessions"] == 3  # refused 3 times, then escalated


def test_without_live_the_ai_cases_cost_nothing():
    [case, *_] = cases("ai_dax_cases.jsonl")
    assert sut.LIVE is None and sut.translate_dax(case)["sql"] is None
