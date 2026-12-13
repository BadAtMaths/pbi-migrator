"""reconcile: golden exports vs app queries. Snowflake is emulated in DuckDB (evals/graders/reconcile_grader.py)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from graders.reconcile_grader import emulated_snowflake
from pbimig import main
from pbimig.check_fields import run_check_fields
from pbimig.migration_config import validate_config
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.reconcile import compare, render_literal, run_reconcile, snow_runner
from pbimig.translate_rules import translate_all

FIXTURE = Path(__file__).parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales"
DATA = FIXTURE / "snowflake_data"


@pytest.fixture(scope="module")
def prepared(tmp_path_factory) -> Path:
    folder = create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    return folder


@pytest.fixture
def folder(prepared, tmp_path) -> Path:
    return Path(shutil.copytree(prepared, tmp_path / "tiny"))


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


# ---------- compare ----------

def test_compare_matching_rows_in_any_order():
    golden = [["region", "Total Sales"], ["West", "1,234.5"], ["East", ""]]
    result = compare(golden, ["total_sales", "region"], [(None, "East"), (1234.5, "West")], {"total_sales"})
    assert result["status"] == "pass", result


def test_compare_reports_counts_never_values():
    golden = [["region", "Margin %"], ["West", "12.5%"], ["North", "-10%"], ["Lost", "1"]]
    rows = [("West", 0.125), ("North", -0.11), ("South", 0.3)]
    result = compare(golden, ["region", "margin_pct"], rows, {"margin_pct"})
    assert result["status"] == "fail"
    assert (result["missing_rows"], result["extra_rows"], result["value_mismatches"]) == (1, 1, {"margin_pct": 1})
    assert result["max_relative_diff"] == {"margin_pct": 0.1}
    text = json.dumps(result)
    assert "North" not in text and "Lost" not in text and "0.11" not in text  # the AI reads this: no data


def test_compare_refuses_wrong_grain_and_unknown_columns():
    assert "same key" in compare([["region", "Total Sales"], ["W", "1"], ["W", "2"]], ["region", "total_sales"],
                                 [("W", 3)], {"total_sales"})["reason"]
    assert "not in the query output" in compare([["city", "Total Sales"], ["X", "1"]], ["region", "total_sales"],
                                                [("X", 1)], {"total_sales"})["reason"]


def test_compare_blank_against_number_fails():
    result = compare([["Total Sales"], [""]], ["total_sales"], [(0,)], {"total_sales"})
    assert result["value_mismatches"] == {"total_sales": 1}


# ---------- rendering ----------

PARAMS = [{"name": "store_region", "sql": "store.region", "text": True}]


def test_render_literal():
    sql = "SELECT 1 WHERE {{store_region}}"
    assert render_literal(sql, PARAMS, {}) == "SELECT 1 WHERE TRUE"
    assert render_literal(sql, PARAMS, {"store_region": ["O'Brien"]}) == \
        "SELECT 1 WHERE UPPER(store.region) IN (UPPER('O''Brien'))"
    with pytest.raises(ValueError, match="backslash"):
        render_literal(sql, PARAMS, {"store_region": ["a\\b"]})
    with pytest.raises(ValueError, match="unknown slicer"):
        render_literal(sql, PARAMS, {"city": ["X"]})


def test_snow_runner_builds_command_and_reads_both_json_shapes():
    calls = []

    def fake(cmd, **kwargs):
        calls.append(cmd)
        out = [[{"X": 1}], [{"region": "West", "total_sales": 150}]] if len(calls) == 1 else []
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
    run = snow_runner({"connection": "dev"}, run=fake)
    assert run("SELECT 1", "ANALYST_WEST") == (["region", "total_sales"], [("West", 150)])
    assert calls[0][-2:] == ["--role", "ANALYST_WEST"] and calls[0][:3] == ["snow", "sql", "--connection"]
    assert run("SELECT 1") == ([], [])


# ---------- the whole run ----------

def test_fixture_reconciles(folder):
    result = run_reconcile(folder, runner=emulated_snowflake(DATA))
    assert result["passed"] and result["pass_rate_pct"] == 100.0 and result["critical_pass_rate_pct"] == 100.0
    assert {c["file"]: c["critical"] for c in result["comparisons"]}["overview_table01.csv"] is False
    saved = json.loads((folder / "output" / "reconciliation.json").read_text(encoding="utf-8"))
    assert saved == result and "West" not in json.dumps(saved)  # selections and values stay out
    assert "passed" in (folder / "output" / "reconciliation_report.md").read_text(encoding="utf-8")
    parity = json.loads((folder / "output" / "app" / "parity.json").read_text(encoding="utf-8"))
    assert parity == {"pass_rate_pct": 100.0, "verified": True}  # the app banner reads this


def test_wrong_critical_number_fails(folder):
    (folder / "input" / "golden" / "overview_bar01_west.csv").write_text("region,Total Sales\nWest,151\n",
                                                                       encoding="utf-8")
    result = run_reconcile(folder, runner=emulated_snowflake(DATA))
    bad = [c for c in result["comparisons"] if c["status"] != "pass"]
    assert not result["passed"] and [c["file"] for c in bad] == ["overview_bar01_west.csv"] and bad[0]["critical"]
    assert json.loads((folder / "output" / "app" / "parity.json").read_text("utf-8"))["verified"] is False


def test_threshold_applies_to_non_critical_failures(folder):
    (folder / "input" / "golden" / "overview_table01.csv").write_text("region,Margin %\nEast,0.5\nNorth,-0.1\n"
                                                                    "West,0.166666666666667\n", encoding="utf-8")
    assert not run_reconcile(folder, runner=emulated_snowflake(DATA))["passed"]  # default threshold 100
    edit_yaml(folder / "policy.yaml", lambda p: p.update(min_reconcile_pass_rate_pct=80))
    result = run_reconcile(folder, runner=emulated_snowflake(DATA))
    assert result["passed"] and result["pass_rate_pct"] == 80.0


def test_rls_needs_two_roles(folder):
    model = json.loads((folder / "parsed" / "model.json").read_text(encoding="utf-8"))
    model["summary"]["has_rls"] = True
    (folder / "parsed" / "model.json").write_text(json.dumps(model), encoding="utf-8")
    result = run_reconcile(folder, runner=emulated_snowflake(DATA))
    assert not result["passed"] and "two roles" in result["problems"][0] and result["comparisons"] == []
    edit_yaml(folder / "input" / "migration_config.yaml",
              lambda c: [g.update(role=r) for g, r in zip(c["golden"], ["WEST_ROLE", "EAST_ROLE"])])
    assert run_reconcile(folder, runner=emulated_snowflake(DATA))["passed"]


def test_needs_real_mode_without_a_runner(folder):
    result = run_reconcile(folder)  # fixture policy is prototype_synthetic
    assert not result["passed"] and "reconcile needs real data" in result["problems"][0]


def test_untranslated_visual_is_an_error_not_a_crash(folder):
    queries = folder / "output" / "app" / "sql" / "queries.json"
    q = json.loads(queries.read_text(encoding="utf-8"))
    del q["overview_table01"]
    queries.write_text(json.dumps(q), encoding="utf-8")
    statuses = {c["file"]: c["status"] for c in run_reconcile(folder, runner=emulated_snowflake(DATA))["comparisons"]}
    assert statuses["overview_table01.csv"] == "error" and statuses["overview_card01.csv"] == "pass"


def test_report_map_gets_reconciled(folder):
    entries = [{"id": "measure:sales[Total Sales]", "reconciled": "n/a"}, {"id": "visual:bar01"},
               {"id": "visual:slicer01"}]
    (folder / "output" / "report_map.json").write_text(json.dumps(entries), encoding="utf-8")
    run_reconcile(folder, runner=emulated_snowflake(DATA))
    got = {e["id"]: e["reconciled"] for e in json.loads((folder / "output" / "report_map.json").read_text("utf-8"))}
    assert got == {"measure:sales[Total Sales]": "n/a", "visual:bar01": "pass", "visual:slicer01": "not_tested"}


def test_config_role_must_be_plain():
    config = yaml.safe_load((FIXTURE / "migration_config.yaml").read_text(encoding="utf-8"))
    config["golden"][0]["role"] = "X; DROP"
    assert any("role must be" in p for p in validate_config(config))


def test_cli(folder, tmp_path):
    assert main(["reconcile", "--folder", str(folder)]) == 1      # synthetic-only policy
    assert main(["reconcile", "--folder", str(tmp_path)]) == 2    # nothing there
