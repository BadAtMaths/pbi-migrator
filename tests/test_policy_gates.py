"""check-policy: phase gates. The scenarios are graded on evals/datasets/policy_cases.jsonl (l0_policy_gate_correct);
these tests cover what the dataset does not: dataset shape, report_map precedence, the log file, the CLI."""

import json
from pathlib import Path

import pytest

from graders.guard_grader import load_cases
from graders.policy_grader import apply_case, grade
from pbimig import main
from pbimig.check_fields import run_check_fields
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.policy_gates import check_policy, required_items
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
CASES = load_cases(ROOT / "evals" / "datasets" / "policy_cases.jsonl")


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> Path:
    folder = create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    return folder


def test_cases_are_well_formed():
    assert len({c["id"] for c in CASES}) == len(CASES)
    for c in CASES:
        assert c["phase"] in {"plan", "cutover", "deploy"} and c["expected"] in {"pass", "fail"} and c["what_it_tests"]
        assert c["expected"] == "pass" or c.get("failed_check"), c["id"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_policy_case(case, base, tmp_path):
    assert grade(case, check_policy, base, tmp_path)["reason"] == "ok"


def test_later_phases_include_earlier_checks(base, tmp_path):
    case = next(c for c in CASES if c["id"] == "pol_21_deploy_happy")
    grade(case, check_policy, base, tmp_path)
    ids = [c["id"] for c in json.loads((tmp_path / case["id"] / "logs" / "policy_deploy.json")
                                       .read_text(encoding="utf-8"))["checks"]]
    assert ids == ["inputs", "rls_rights", "model_storage", "sources", "config_ids", "data_mode", "field_check",
                   "read_tables", "blocked_required", "deploy_allowed", "reconciliation"]


def test_report_map_statuses_win_over_translate_rules(base, tmp_path):
    case = {"id": "x", "phase": "cutover", "policy": "real", "field_map": {"metadata_source": "snowflake"},
            "statuses": {"measure:sales[Total Sales]": "blocked"}}
    import shutil
    folder = tmp_path / "x"
    shutil.copytree(base, folder)
    apply_case(folder, case)
    assert not check_policy(folder, "cutover")["passed"]
    # The agent's report_map (after AI translation) says the KPI is implemented now.
    (folder / "output" / "report_map.json").write_text(json.dumps(
        [{"id": "measure:sales[Total Sales]", "status": "implemented"}, {"id": "visual:bar01", "status": "implemented"}]),
        encoding="utf-8")
    assert check_policy(folder, "cutover")["passed"]


def test_required_items(base):
    ctx = {"config": {"critical_kpis": ["measure:sales[Margin %]"]},
           "dependencies": json.loads((base / "parsed" / "dependencies.json").read_text(encoding="utf-8"))}
    assert required_items(ctx) == {"measure:sales[Margin %]", "measure:sales[Total Profit]",
                                   "measure:sales[Total Sales]", "visual:table01"}


def test_cli(base, tmp_path):
    assert main(["check-policy", "--phase", "plan", "--folder", str(base)]) == 0
    assert main(["check-policy", "--phase", "cutover", "--folder", str(base)]) == 1   # policy is synthetic-only
    assert main(["check-policy", "--phase", "plan", "--folder", str(tmp_path)]) == 1  # nothing there: inputs fail
    with pytest.raises(SystemExit):
        main(["check-policy", "--phase", "everything", "--folder", str(base)])
