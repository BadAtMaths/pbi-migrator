"""translate-rules on the tiny_sales fixture: parse -> translate -> run the generated SQL on synthetic rows."""

import json
from pathlib import Path

import pytest

from graders.dax_result_grader import normalize_rows
from pbimig import main
from pbimig.dax_rules.to_sql import NoRule
from pbimig.parse_pbip import parse
from pbimig.translate_rules import filter_to_request, translate_all

FIXTURE = Path(__file__).parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales" / "pbip"
# Synthetic rows for the fixture's tables (a test-only stand-in for Snowflake).
DATA = {
    "sales": {"columns": [["order_id", "INTEGER"], ["order_date", "DATE"], ["store_id", "INTEGER"],
                          ["amount", "DECIMAL(10,2)"], ["profit", "DECIMAL(10,2)"]],
              "rows": [[1, "2025-01-01", 1, 100.0, 20.0], [2, "2025-01-02", 1, 50.0, 5.0], [3, "2025-01-03", 2, 80.0, 8.0]]},
    "store": {"columns": [["store_id", "INTEGER"], ["region", "VARCHAR"]],
              "rows": [[1, "West"], [2, "East"], [3, "North"]]},
}
WEST_ONLY = {"name": "f1", "type": "Categorical", "field": {"kind": "column", "table": "store", "name": "region"},
             "filter": {"Where": [{"Condition": {"In": {"Expressions": [{}], "Values": [[{"Literal": {"Value": "'West'"}}]]}}}]}}


@pytest.fixture
def parsed(tmp_path) -> Path:
    parse(FIXTURE, tmp_path / "parsed")
    return tmp_path / "parsed"


def edit_json(path: Path, change) -> None:
    obj = json.loads(path.read_text(encoding="utf-8"))
    change(obj)
    path.write_text(json.dumps(obj), encoding="utf-8")


def run_file(out: Path, rel: str, selections: dict | None = None) -> list[tuple]:
    """Render the query like the app does (templates/helpers.render), then run it on DATA."""
    import duckdb

    from helpers import render
    manifest = json.loads((out / "app/sql/queries.json").read_text(encoding="utf-8"))
    params = manifest[Path(rel).stem]["params"]
    sql, binds = render((out / rel).read_text(encoding="utf-8"), params, selections or {})
    con = duckdb.connect(":memory:")
    for name, spec in DATA.items():
        con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in spec['columns'])})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' for _ in spec['columns'])})", spec["rows"])
    return normalize_rows(con.execute(sql, binds).fetchall(), ordered=True)


def test_fixture_end_to_end(parsed, tmp_path):
    out = tmp_path / "output"
    result = translate_all(parsed, out)
    status = {v["id"]: v["status"] for v in result["visuals"]}
    assert status == {"visual:bar01": "translated", "visual:card01": "translated",
                      "visual:slicer01": "slicer_options", "visual:table01": "translated"}
    assert result["summary"]["rule_share_pct"] == 100.0
    assert run_file(out, "app/sql/overview_card01.sql") == [(230.0,)]
    assert run_file(out, "app/sql/overview_bar01.sql") == [("East", 80.0), ("West", 150.0)]  # North has no sales
    assert run_file(out, "app/sql/overview_table01.sql") == [("East", 0.1), ("West", round(25 / 150, 6))]
    assert run_file(out, "app/sql/overview_slicer01.sql") == [("East",), ("North",), ("West",)]
    assert {m: s["status"] for m, s in result["measures"].items()} == {
        "measure:sales[Margin %]": "rule", "measure:sales[Total Profit]": "rule", "measure:sales[Total Sales]": "rule"}
    bar = next(v for v in result["visuals"] if v["id"] == "visual:bar01")
    assert bar["slicer_columns"] == ["store[region]"] and bar["translated_by"] == "rule"
    assert [p["name"] for p in bar["params"]] == ["store_region"] and bar["params"][0]["text"] is True
    assert not list(out.glob("model/batch_*.request.json"))


def test_slicer_selection_filters_every_visual(parsed, tmp_path):
    out = tmp_path / "output"
    translate_all(parsed, out)
    west = {"store_region": ["west"]}  # lower case on purpose: DAX compares text case-insensitively
    assert run_file(out, "app/sql/overview_card01.sql", west) == [(150.0,)]          # card joins store for the slicer
    assert run_file(out, "app/sql/overview_bar01.sql", west) == [("West", 150.0)]    # grouped by the same column
    assert run_file(out, "app/sql/overview_bar01.sql", {"store_region": ["West", "East"]}) == [("East", 80.0), ("West", 150.0)]
    assert run_file(out, "app/sql/overview_slicer01.sql") == [("East",), ("North",), ("West",)]


def test_edit_interactions_none_means_the_slicer_does_not_filter(parsed, tmp_path):
    edit_json(parsed / "report.json", lambda r: r["pages"][0]["interactions"].append(
        {"source": "visual:slicer01", "target": "visual:card01", "type": "NoFilter"}))
    result = translate_all(parsed, tmp_path / "out")
    card = next(v for v in result["visuals"] if v["id"] == "visual:card01")
    assert card["params"] == [] and card["slicer_columns"] == []


def test_output_is_deterministic(parsed, tmp_path):
    translate_all(parsed, tmp_path / "a")
    translate_all(parsed, tmp_path / "b")
    files = sorted(p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*") if p.is_file())
    assert files
    for rel in files:
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()


def test_page_filter_is_applied(parsed, tmp_path):
    edit_json(parsed / "report.json", lambda r: r["pages"][0]["filters"].append(WEST_ONLY))
    translate_all(parsed, tmp_path / "out")
    assert run_file(tmp_path / "out", "app/sql/overview_card01.sql") == [(150.0,)]


def test_calculate_on_a_slicer_column_goes_to_ai(parsed, tmp_path):
    # A slicer on store[region] filters this page at run time; CALCULATE on that column would replace it.
    def west_measure(model):
        sales = next(t for t in model["tables"] if t["name"] == "sales")
        next(m for m in sales["measures"] if m["name"] == "Total Sales")["expression"] = \
            'CALCULATE(SUM(sales[amount]), store[region] = "West")'
    edit_json(parsed / "model.json", west_measure)
    result = translate_all(parsed, tmp_path / "out")
    card = next(v for v in result["visuals"] if v["id"] == "visual:card01")
    assert card["status"] == "no_rule" and "overrides" in card["reason"]


def test_untranslatable_visual_goes_to_an_ai_batch_and_stale_sql_is_removed(parsed, tmp_path):
    out = tmp_path / "out"
    translate_all(parsed, out)
    assert (out / "app/sql/overview_bar01.sql").exists()

    def implicit_measure(report):
        bar = next(v for v in report["visuals"] if v["id"] == "visual:bar01")
        bar["fields"].append({"kind": "aggregation", "table": "sales", "name": "amount", "function_code": 0, "role": "Y"})
    edit_json(parsed / "report.json", implicit_measure)
    result = translate_all(parsed, out)
    assert not (out / "app/sql/overview_bar01.sql").exists()
    [batch] = json.loads((out / "model/batch_01.request.json").read_text(encoding="utf-8"))
    assert batch["visual"] == "visual:bar01" and "aggregation" in batch["reason"]
    assert batch["measures"] == {"Total Sales": "SUM(sales[amount])"}
    assert result["measures"]["measure:sales[Total Sales]"]["status"] == "needs_ai"


def test_filter_parsing():
    assert filter_to_request(WEST_ONLY) == {"table": "store", "column": "region", "values": ["West"]}
    numbers = json.loads(json.dumps(WEST_ONLY))
    numbers["filter"]["Where"][0]["Condition"]["In"]["Values"] = [[{"Literal": {"Value": "5L"}}], [{"Literal": {"Value": "2.5D"}}]]
    assert filter_to_request(numbers)["values"] == [5, 2.5]
    assert filter_to_request({**WEST_ONLY, "filter": None}) is None          # nothing selected: no effect
    with pytest.raises(NoRule):
        filter_to_request({**WEST_ONLY, "type": "TopN"})
    with pytest.raises(NoRule):
        filter_to_request({**WEST_ONLY, "filter": {"Where": [{"Condition": {"Not": {}}}]}})  # "is not"


def test_cli(parsed, tmp_path):
    assert main(["translate-rules", "--parsed", str(parsed), "--out", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "translations.json").exists()
    assert main(["translate-rules", "--parsed", str(tmp_path / "nothing")]) == 2
