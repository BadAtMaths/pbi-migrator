"""synth-data: made-up CSVs from definitions that keep joins and filters working, byte-identical per seed."""

import csv
import json
from pathlib import Path

import duckdb
import pytest

from helpers import render
from pbimig import main
from pbimig.parse_pbip import parse
from pbimig.synth_data import DATE_DAYS, SynthError, synth_all
from pbimig.translate_rules import translate_all

FIXTURE = Path(__file__).parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales" / "pbip"
ATLANTIS = {"name": "f1", "type": "Categorical", "field": {"kind": "column", "table": "store", "name": "region"},
            "filter": {"Where": [{"Condition": {"In": {"Expressions": [{}],
                                                       "Values": [[{"Literal": {"Value": "'Atlantis'"}}]]}}}]}}


@pytest.fixture
def parsed(tmp_path) -> Path:
    parse(FIXTURE, tmp_path / "parsed")
    return tmp_path / "parsed"


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def column(name: str, data_type: str, **extra) -> dict:
    return {"name": name, "data_type": data_type, "is_calculated": False, "is_field_parameter": False, **extra}


def write_model(folder: Path, tables: list, relationships: list, report: dict | None = None) -> Path:
    folder.mkdir()
    (folder / "model.json").write_text(json.dumps({"tables": tables, "relationships": relationships}), encoding="utf-8")
    report = report or {"filters": [], "pages": [], "visuals": []}
    (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
    return folder


def test_keys_are_unique_and_foreign_keys_match(parsed, tmp_path):
    result = synth_all(parsed, tmp_path / "syn")
    assert {t: s["rows"] for t, s in result["tables"].items()} == {"sales": 200, "store": 12}
    stores, sales = read(tmp_path / "syn" / "store.csv"), read(tmp_path / "syn" / "sales.csv")
    keys = [s["store_id"] for s in stores]
    assert len(set(keys)) == len(keys) and "" not in keys
    assert {s["store_id"] for s in sales} <= set(keys)          # every sale joins to a store
    assert {"region 1", "region 2", "region 3", "region 4", "region 5"} <= {s["region"] for s in stores}
    assert "Not real data" in result["note"]


def test_same_seed_same_bytes_and_stale_files_removed(parsed, tmp_path):
    out = tmp_path / "syn"
    synth_all(parsed, out)
    first = {p.name: p.read_bytes() for p in out.iterdir()}
    (out / "old_table.csv").write_text("x\n1\n", encoding="utf-8")
    synth_all(parsed, out)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == first   # identical, stale CSV gone
    assert all(b"\r\n" not in data for data in first.values())
    synth_all(parsed, tmp_path / "other", seed=7)
    assert (tmp_path / "other" / "sales.csv").read_bytes() != first["sales.csv"]


@pytest.mark.parametrize("level", ["page", "report"])
def test_filter_values_are_seeded_so_filtered_visuals_have_rows(parsed, tmp_path, level):
    report = json.loads((parsed / "report.json").read_text(encoding="utf-8"))
    # A value no made-up pool would contain, on a page filter or a report-level filter.
    (report["pages"][0]["filters"] if level == "page" else report["report_filters"]).append(ATLANTIS)
    (parsed / "report.json").write_text(json.dumps(report), encoding="utf-8")
    translate_all(parsed, tmp_path / "output")
    synth_all(parsed, tmp_path / "output" / "app" / "synthetic")
    assert "Atlantis" in {s["region"] for s in read(tmp_path / "output" / "app" / "synthetic" / "store.csv")}
    con = duckdb.connect(":memory:")
    for name in ("sales", "store"):
        path = (tmp_path / "output" / "app" / "synthetic" / f"{name}.csv").as_posix()
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_csv_auto('{path}')")
    manifest = json.loads((tmp_path / "output" / "app" / "sql" / "queries.json").read_text(encoding="utf-8"))
    for spec in manifest.values():
        sql, binds = render((tmp_path / "output" / "app" / "sql" / spec["file"]).read_text(encoding="utf-8"),
                            spec["params"], {})
        assert con.execute(sql, binds).fetchall(), spec["file"]


def test_date_table_covers_two_years_and_facts_fall_inside(tmp_path):
    parsed = write_model(tmp_path / "parsed", [
        {"name": "dates", "columns": [column("date", "dateTime"), column("year", "int64")]},
        {"name": "sales", "columns": [column("order_date", "dateTime"), column("amount", "decimal")]},
    ], [{"from_table": "sales", "from_column": "order_date", "to_table": "dates", "to_column": "date",
         "to_cardinality": "one"}])
    synth_all(parsed, tmp_path / "syn")
    dates = [r["date"] for r in read(tmp_path / "syn" / "dates.csv")]
    assert len(dates) == DATE_DAYS and dates[0] == "2024-01-01" and dates[-1] == "2025-12-31"
    assert {r["order_date"] for r in read(tmp_path / "syn" / "sales.csv")} <= set(dates)


def test_calculated_and_parameter_tables_get_no_csv(tmp_path):
    parsed = write_model(tmp_path / "parsed", [
        {"name": "sales", "columns": [column("amount", "double"),
                                      column("net", "double", is_calculated=True)]},
        {"name": "calc", "is_calculated_table": True, "columns": [column("x", "int64")]},
        {"name": "Metric", "columns": [column("Metric", "string", is_field_parameter=True)]},
    ], [])
    result = synth_all(parsed, tmp_path / "syn")
    assert sorted(p.name for p in (tmp_path / "syn").glob("*.csv")) == ["sales.csv"]
    assert result["tables"]["sales"]["made_up_calculated_columns"] == ["net"]


def test_unsafe_table_name_is_refused(tmp_path):
    parsed = write_model(tmp_path / "parsed", [{"name": "../evil", "columns": [column("a", "string")]}], [])
    with pytest.raises(SynthError, match="file names"):
        synth_all(parsed, tmp_path / "syn")


def test_cli(parsed, tmp_path):
    assert main(["synth-data", "--parsed", str(parsed), "--out", str(tmp_path / "syn")]) == 0
    assert (tmp_path / "syn" / "manifest.json").is_file()
    assert main(["synth-data", "--parsed", str(tmp_path / "nothing")]) == 2
