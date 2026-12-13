"""check-fields: needed tables/columns mapped to Snowflake names and checked against metadata (never rows)."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from pbimig import main
from pbimig.check_fields import run_check_fields
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse

FIXTURE = Path(__file__).parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales"
METADATA = (FIXTURE / "snowflake_columns.csv").read_text(encoding="utf-8")
REAL_POLICY = {"policy_version": 1, "max_data_mode": "real", "min_parse_coverage_pct": 95,
               "min_reconcile_pass_rate_pct": 95, "deploy": {"allowed": False},
               "snowflake": {"connection": "dev", "account": "ORG-DEV", "role": "READER",
                             "read_tables": ["SALES_DB.MART.SALES", "SALES_DB.MART.STORE"]}}


@pytest.fixture
def folder(tmp_path) -> Path:
    f = create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                         tmp_path, snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(f / "input" / "pbip", f / "parsed")
    return f


def set_metadata(folder: Path, text: str | None) -> None:
    path = folder / "input" / "snowflake_columns.csv"
    path.unlink()
    if text is not None:
        path.write_text(text, encoding="utf-8")


def edit_json(path: Path, change) -> None:
    obj = json.loads(path.read_text(encoding="utf-8"))
    change(obj)
    path.write_text(json.dumps(obj), encoding="utf-8")


def statuses(result: dict) -> dict:
    return {cid: c["status"] for cid, c in result["columns"].items()}


def test_fixture_passes_with_snowflake_names(folder):
    result = run_check_fields(folder)
    assert result["passed"] and result["metadata_source"] == "input_file"
    assert statuses(result) == {"column:sales[amount]": "ok", "column:sales[profit]": "ok",
                                "column:sales[store_id]": "ok", "column:store[region]": "ok",
                                "column:store[store_id]": "ok"}  # join keys are needed too; order_id is not
    assert result["columns"]["column:sales[amount]"]["snowflake_column"] == "AMOUNT"
    assert result["tables"]["store"] == {"snowflake": "SALES_DB.MART.STORE", "source": "m", "reason": None}
    first = (folder / "parsed" / "field_map.json").read_bytes()
    run_check_fields(folder)
    assert (folder / "parsed" / "field_map.json").read_bytes() == first and b"\r\n" not in first


def test_missing_column_and_missing_table_fail(folder):
    set_metadata(folder, "\n".join(l for l in METADATA.splitlines() if ",PROFIT," not in l))
    result = run_check_fields(folder)
    assert not result["passed"] and statuses(result)["column:sales[profit]"] == "missing_column"
    set_metadata(folder, "\n".join(l for l in METADATA.splitlines() if ",STORE," not in l))
    assert statuses(run_check_fields(folder))["column:store[region]"] == "missing_table"


def test_no_metadata_is_unverified_but_passes_below_real_mode(folder):
    set_metadata(folder, None)
    result = run_check_fields(folder)
    assert result["passed"] and set(statuses(result).values()) == {"unverified"}
    assert result["columns"]["column:sales[amount]"]["snowflake_column"] == "AMOUNT"  # still mapped by name


def test_non_snowflake_source_needs_a_mapping(folder):
    def excel_store(model):
        store = next(t for t in model["tables"] if t["name"] == "store")
        store["partitions"][0]["m"]["snowflake_object"] = None
    edit_json(folder / "parsed" / "model.json", excel_store)
    result = run_check_fields(folder)
    assert not result["passed"] and statuses(result)["column:store[region]"] == "no_source"
    config = yaml.safe_load((folder / "input" / "migration_config.yaml").read_text(encoding="utf-8"))
    config["source_mapping"] = {"table:store": "SALES_DB.MART.STORE"}
    (folder / "input" / "migration_config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    result = run_check_fields(folder)
    assert result["passed"] and result["tables"]["store"]["source"] == "config"


def test_calculated_columns_pass_and_type_mismatch_is_only_a_warning(folder):
    def calculated_profit(model):
        sales = next(t for t in model["tables"] if t["name"] == "sales")
        next(c for c in sales["columns"] if c["name"] == "profit")["is_calculated"] = True
    edit_json(folder / "parsed" / "model.json", calculated_profit)
    set_metadata(folder, METADATA.replace("AMOUNT,NUMBER", "AMOUNT,TEXT"))
    result = run_check_fields(folder)
    assert result["passed"] and statuses(result)["column:sales[profit]"] == "calculated"
    assert "type warning" in result["columns"]["column:sales[amount]"]["reason"]


def fake_snow(rows: list | None = None, returncode: int = 0, seen: list | None = None):
    def run(cmd, **kwargs):
        assert cmd[:2] == ["snow", "sql"] and kwargs["timeout"] > 0
        if seen is not None:
            seen.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, returncode, stdout=json.dumps(rows or []), stderr="no access")
    return run


def real_rows(skip: str = "") -> list:
    lines = [l.split(",") for l in METADATA.splitlines()[1:] if not skip or skip not in l]
    return [dict(zip(["TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME", "COLUMN_NAME", "DATA_TYPE"], l)) for l in lines]


def test_real_mode_reads_metadata_only_for_allowed_tables(folder):
    (folder / "policy.yaml").write_text(yaml.safe_dump(REAL_POLICY), encoding="utf-8")
    seen: list = []
    result = run_check_fields(folder, run=fake_snow(real_rows(), seen=seen))
    assert result["passed"] and result["metadata_source"] == "snowflake"
    assert len(seen) == 1 and "INFORMATION_SCHEMA.COLUMNS" in seen[0] and "'SALES', 'STORE'" in seen[0]

    narrow = {**REAL_POLICY, "snowflake": {**REAL_POLICY["snowflake"], "read_tables": ["SALES_DB.MART.SALES"]}}
    (folder / "policy.yaml").write_text(yaml.safe_dump(narrow), encoding="utf-8")
    seen.clear()
    result = run_check_fields(folder, run=fake_snow(real_rows(",STORE,"), seen=seen))
    assert statuses(result)["column:store[region]"] == "not_allowed" and "STORE" not in seen[0]

    (folder / "policy.yaml").write_text(yaml.safe_dump(REAL_POLICY), encoding="utf-8")
    result = run_check_fields(folder, run=fake_snow(returncode=1))
    assert not result["passed"] and "no access" in result["problems"][0]


def test_cli(folder, tmp_path):
    assert main(["check-fields", "--folder", str(folder)]) == 0
    set_metadata(folder, "\n".join(l for l in METADATA.splitlines() if ",PROFIT," not in l))
    assert main(["check-fields", "--folder", str(folder)]) == 1
    assert main(["check-fields", "--folder", str(tmp_path / "nothing")]) == 2


# --- real_sources.sql: the WITH prefix real mode puts in front of every query --------------------------

def test_real_sources_file(folder):
    run_check_fields(folder)
    lines = (folder / "output" / "app" / "real_sources.sql").read_text(encoding="utf-8").splitlines()
    assert [l for l in lines if not l.startswith("--")] == [
        'sales AS (SELECT "AMOUNT" AS amount, "PROFIT" AS profit, "STORE_ID" AS store_id FROM SALES_DB.MART.SALES),',
        'store AS (SELECT "REGION" AS region, "STORE_ID" AS store_id FROM SALES_DB.MART.STORE)']


def test_failed_check_removes_real_sources(folder):
    run_check_fields(folder)
    set_metadata(folder, "\n".join(l for l in METADATA.splitlines() if ",PROFIT," not in l))
    run_check_fields(folder)
    assert not (folder / "output" / "app" / "real_sources.sql").exists()  # a stale mapping is never used


def test_real_sources_names_match_the_query_builder(folder):
    # Names that need quotes (space, reserved word) are written exactly like the generated SQL writes them,
    # so they resolve to the same objects under Snowflake's case rules.
    from pbimig.dax_rules.to_sql import ident

    def rename(model):
        store = next(t for t in model["tables"] if t["name"] == "store")
        store["name"] = "Store List"
        next(c for c in store["columns"] if c["name"] == "region")["name"] = "Date"
        for rel in model["relationships"]:
            rel["to_table"] = "Store List"

    edit_json(folder / "parsed" / "model.json", rename)
    deps = folder / "parsed" / "dependencies.json"
    deps.write_text(deps.read_text(encoding="utf-8").replace("column:store[region]", "column:Store List[Date]"),
                    encoding="utf-8")
    run_check_fields(folder)
    text = (folder / "output" / "app" / "real_sources.sql").read_text(encoding="utf-8")
    assert ident("Store List") == '"Store List"' and ident("Date") == '"Date"'
    assert '"Store List" AS (SELECT "REGION" AS "Date", "STORE_ID" AS store_id FROM SALES_DB.MART.STORE)' in text


def test_table_used_only_for_counting_rows(folder):
    def count_only(d):
        d["in_scope_columns"] = []
        d["in_scope_measures"] = ["measure:sales[Order Count]"]
        d["items"] = {"measure:sales[Order Count]": d["items"]["measure:sales[Order Count]"]}
    edit_json(folder / "parsed" / "dependencies.json", count_only)
    assert run_check_fields(folder)["passed"]
    text = (folder / "output" / "app" / "real_sources.sql").read_text(encoding="utf-8")
    assert "sales AS (SELECT 1 AS _pbimig_row FROM SALES_DB.MART.SALES)" in text
