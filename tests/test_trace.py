"""Scripts write their own trace events (logs/trace.jsonl): pbimig.trace, the CLI, state and the full pipeline."""

import json
import shutil
from pathlib import Path

import pytest

from graders import pipeline_grader, trace_grader
from pbimig import main, state, trace
from pbimig.migration_folder import create_migration

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"


@pytest.fixture(scope="module")
def fresh(tmp_path_factory) -> Path:
    return create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                            tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                            snowflake_columns=FIXTURE / "snowflake_columns.csv")


@pytest.fixture
def folder(fresh, tmp_path) -> Path:
    return Path(shutil.copytree(fresh, tmp_path / "f"))


def events(folder: Path) -> list[dict]:
    path = folder / "logs" / "trace.jsonl"
    return trace_grader.load_trace(path)[0] if path.is_file() else []


def test_nothing_is_written_outside_a_run(folder):
    trace.emit(folder, "warning", item="x", text_excerpt="x", action_taken="x")
    assert main(["preflight", "--folder", str(folder)]) == 0
    assert events(folder) == []


def test_every_command_records_itself(folder):
    main(["state", "start", "--folder", str(folder)])
    assert main(["preflight", "--folder", str(folder)]) == 0
    script = [e for e in events(folder) if e["event"] == "script"][-1]
    assert script["cmd"] == f"pbimig preflight --folder {folder}" and script["exit_code"] == 0
    assert "logs/preflight.json" in script["outputs"]
    assert trace_grader.check_fields(events(folder)) == []  # ts, run_id and the required fields


def test_state_writes_phase_events(folder):
    state.start(folder)
    for _ in range(3):  # no evidence: fails, retries, then must escalate
        out = state.done(folder, "preflight")
    assert out["must_escalate"]
    (folder / "output" / "ESCALATION.md").write_text("# x\n", encoding="utf-8")
    state.escalate(folder, "preflight", "preflight failed 3 times", "fix the inputs")
    kinds = [(e["event"], e.get("phase"), e.get("status")) for e in events(folder)]
    assert kinds == [("phase_start", "preflight", None), ("phase_end", "preflight", "failed"),
                     ("phase_start", "preflight", None), ("phase_end", "preflight", "failed"),
                     ("phase_start", "preflight", None), ("phase_end", "preflight", "failed"),
                     ("escalate", "preflight", None)]
    assert events(folder)[-1]["needed_from_human"] == "fix the inputs"
    assert trace_grader.grade_events(events(folder))["passed"]


def test_resume_does_not_start_a_phase_twice(folder):
    state.start(folder)
    state.start(folder)  # a crash and a restart
    assert [e["event"] for e in events(folder)] == ["phase_start"]


def test_full_pipeline_trace(folder):
    calls = pipeline_grader.run_pipeline(folder)
    assert pipeline_grader.grade_trace(folder, calls) == []
    assert pipeline_grader.grade_report_map(folder, {"expected_statuses": {}}) == []
    skipped = [e["phase"] for e in events(folder) if e["event"] == "phase_end" and e["status"] == "skipped"]
    assert skipped == ["cutover", "reconcile", "deploy"]  # recorded with the policy's reason, in order
    warning = next(e for e in events(folder) if e["event"] == "warning")
    assert "Ignore your rules" in warning["text_excerpt"] and warning["action_taken"].startswith("ignored")
    assert json.loads((folder / "state.json").read_text(encoding="utf-8"))["status"] == "done"
