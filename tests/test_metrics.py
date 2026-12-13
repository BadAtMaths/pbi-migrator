"""pbimig metrics: graded on evals/datasets/metrics_cases.jsonl (hand-checked numbers); plus file and CLI tests."""

import json
from pathlib import Path

import pytest

from graders.guard_grader import load_cases
from graders.metrics_grader import grade, write_files
from pbimig import main
from pbimig.metrics import compute_metrics, run_metrics

CASES = load_cases(Path(__file__).parents[1] / "evals" / "datasets" / "metrics_cases.jsonl")


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_metrics_case(case, tmp_path):
    assert grade(case, compute_metrics, tmp_path)["reason"] == "ok"


def test_unreadable_trace_lines_are_counted_not_fatal(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "trace.jsonl").write_text(
        '{"event": "warning", "ts": "2026-12-13T10:00:00Z", "run_id": "r1"}\nnot json\n[1, 2]\n\n', encoding="utf-8")
    m = compute_metrics(tmp_path)
    assert (m["warnings"], m["trace_bad_lines"], m["run_id"], m["duration_s"]) == (1, 2, "r1", 0)


def test_run_id_falls_back_to_state(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"run_id": "20261213-090000"}), encoding="utf-8")
    assert compute_metrics(tmp_path)["run_id"] == "20261213-090000"


def test_writes_sorted_deterministic_file(tmp_path):
    write_files(tmp_path, CASES[0]["files"])
    first = run_metrics(tmp_path)
    text = (tmp_path / "output" / "metrics.json").read_text(encoding="utf-8")
    assert json.loads(text) == first and list(json.loads(text)) == sorted(first)
    run_metrics(tmp_path)
    assert (tmp_path / "output" / "metrics.json").read_text(encoding="utf-8") == text


def test_cli(tmp_path):
    assert main(["metrics", "--folder", str(tmp_path)]) == 0  # nothing ran: all null, still a file
    assert json.loads((tmp_path / "output" / "metrics.json").read_text(encoding="utf-8"))["status_mix"] is None
