"""pbimig state: graded on evals/datasets/state_cases.jsonl; plus the state file and the CLI."""

import json
import shutil
from pathlib import Path

import pytest

from graders.guard_grader import load_cases
from graders.state_grader import grade
from pbimig import main, state
from pbimig.check_fields import run_check_fields
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
CASES = load_cases(ROOT / "evals" / "datasets" / "state_cases.jsonl")


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> Path:
    folder = create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    return folder


@pytest.fixture
def folder(base, tmp_path) -> Path:
    return Path(shutil.copytree(base, tmp_path / "f"))


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_state_case(case, base, tmp_path):
    assert grade(case, state, base, tmp_path)["reason"] == "ok"


def test_state_file(folder):
    first = state.start(folder)
    saved = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    assert saved["run_id"] == first["run_id"] and len(saved["run_id"]) == 15  # YYYYMMDD-HHMMSS
    assert list(saved["phases"]) == sorted(state.PHASES)  # every phase listed, keys sorted
    assert saved["phases"]["cutover"]["status"] == "skipped" and "max_data_mode" in saved["phases"]["cutover"]["detail"]
    assert state.start(folder)["run_id"] == first["run_id"]  # the same run on resume


def test_failed_gate_explains_why(folder):
    state.start(folder)
    out = state.done(folder, "preflight")
    assert not out["ok"] and "logs/preflight.json missing" in out["detail"]
    assert json.loads((folder / "state.json").read_text(encoding="utf-8"))["phases"]["preflight"]["attempts"] == 1


def test_done_before_start(folder):
    assert "state start" in state.done(folder, "preflight")["detail"]


def test_cli(folder):
    assert main(["state", "start", "--folder", str(folder)]) == 0
    assert main(["state", "done", "--folder", str(folder)]) == 2                       # no --phase
    assert main(["state", "done", "--phase", "preflight", "--folder", str(folder)]) == 1  # no evidence
    (folder / "logs" / "preflight.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
    assert main(["state", "done", "--phase", "preflight", "--folder", str(folder)]) == 0
