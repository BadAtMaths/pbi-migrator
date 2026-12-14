"""pbimig plan (phase 2) and report_map.json, written by code from the scripts' own files."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from graders import report_map_grader
from graders.pipeline_grader import known_ids
from pbimig import main, report_map
from pbimig.build_pages import build_pages
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.plan import clean, run_plan
from pbimig.synth_data import synth_all
from pbimig.translate_rules import translate_all
from pbimig.yaml_rules import InputError

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
EXPECTED = yaml.safe_load((FIXTURE / "expected.yaml").read_text(encoding="utf-8"))["expected_statuses"]


@pytest.fixture(scope="module")
def parsed_base(tmp_path_factory) -> Path:
    folder = create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    return folder


@pytest.fixture
def folder(parsed_base, tmp_path) -> Path:
    return Path(shutil.copytree(parsed_base, tmp_path / "f"))


def statuses(folder: Path) -> dict:
    return {e["id"]: e["status"] for e in json.loads((folder / "output" / "report_map.json").read_text("utf-8"))}


def test_plan_writes_map_and_file_plan(folder):
    assert run_plan(folder)["passed"]
    entries = json.loads((folder / "output" / "report_map.json").read_text(encoding="utf-8"))
    assert report_map_grader.grade_entries(entries, known_ids(folder / "parsed"))["passed"]
    got = statuses(folder)
    assert got["measure:sales[Order Count]"] == "out_of_scope"
    # nothing is translated yet: in-scope items are blocked, with a reason naming the phase that builds them
    assert {got[i] for i in EXPECTED if i != "measure:sales[Order Count]"} == {"blocked"}
    assert all("phase 3" in e["reason"] for e in entries if e["status"] == "blocked")
    plan = (folder / "parsed" / "file_plan.md").read_text(encoding="utf-8")
    assert "app_pages/overview.py" in plan and "overview_bar01.sql" in plan and "check-policy plan: passed" in plan


def test_statuses_follow_the_phases(folder):
    run_plan(folder)
    translate_all(folder / "parsed", folder / "output")
    report_map.refresh(folder)
    assert statuses(folder)["visual:bar01"] == "implemented"  # query translated; the page comes in phase 4
    synth_all(folder / "parsed", folder / "output" / "app" / "synthetic")
    build_pages(folder)
    entries = report_map.refresh(folder)
    assert report_map_grader.status_agreement(entries, EXPECTED) == 1.0
    bar = next(e for e in entries if e["id"] == "visual:bar01")
    assert bar["query"] == "sql/overview_bar01.sql" and bar["streamlit_page"] == "app_pages/overview.py"
    assert bar["translated_by"] == "rule" and bar["reconciled"] == "not_tested"


def test_reconciled_is_kept_and_output_is_stable(folder):
    run_plan(folder)
    path = folder / "output" / "report_map.json"
    entries = json.loads(path.read_text(encoding="utf-8"))
    for e in entries:
        e["reconciled"] = "fail"  # only reconcile sets it; a refresh keeps pass/fail of built items
    path.write_text(json.dumps(entries), encoding="utf-8")
    translate_all(folder / "parsed", folder / "output")
    report_map.refresh(folder)
    first = path.read_bytes()
    assert next(e for e in json.loads(first) if e["id"] == "visual:card01")["reconciled"] == "fail"
    report_map.refresh(folder)
    assert path.read_bytes() == first  # same inputs, same file


def test_out_of_scope_page(folder):
    config = folder / "input" / "migration_config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace("pages: all", "pages: [other_page]"), encoding="utf-8")
    report_map.refresh(folder)
    assert statuses(folder)["visual:bar01"] == "out_of_scope"


def test_failed_gate_is_explained(folder):
    model = folder / "parsed" / "model.json"
    m = json.loads(model.read_text(encoding="utf-8"))
    m["summary"]["has_directquery"] = True
    model.write_text(json.dumps(m), encoding="utf-8")
    assert not run_plan(folder)["passed"]
    assert "check-policy plan: FAILED" in (folder / "parsed" / "file_plan.md").read_text(encoding="utf-8")


def test_report_text_cannot_become_markup():
    assert clean("a`b|c\n## d") == "a'b/c ## d"


def test_missing_inputs(tmp_path):
    with pytest.raises(InputError):
        run_plan(tmp_path)
    assert main(["plan", "--folder", str(tmp_path)]) == 2


def test_cli_refreshes_map_after_translate(folder):
    assert main(["plan", "--folder", str(folder)]) == 0
    assert main(["translate-rules", "--parsed", str(folder / "parsed"), "--out", str(folder / "output")]) == 0
    assert statuses(folder)["measure:sales[Total Sales]"] == "implemented"
