"""ai_check: the reference answers of the AI-only DAX cases are accepted, hostile SQL is not."""

import json
from pathlib import Path

import pytest

import sut
from graders import dax_result_grader
from pbimig import ai_check
from pbimig.ai_request import build_request

DATASETS = Path(__file__).parents[1] / "evals" / "datasets"
AI_CASES = [json.loads(line) for line in (DATASETS / "ai_dax_cases.jsonl").read_text(encoding="utf-8").splitlines()]


def case_request(case: dict) -> dict:
    request = sut.case_to_request(case)
    return build_request(case["id"], "tableEx", "no rule", request, request["measures"])


@pytest.mark.parametrize("case", AI_CASES, ids=lambda c: c["id"])
def test_ai_case_is_only_for_the_ai_and_its_answer_is_allowed(case):
    assert sut.translate_dax(case)["status"] == "no_rule"  # a rule learned it? move the case to dax_cases.jsonl
    result = dax_result_grader.grade(case, case["expected_sql"])
    assert result["passed"], result["reason"]
    assert ai_check.read_sql(case["expected_sql"], case_request(case)) == []


REQUEST = {"visual": "visual:x", "output_columns": [{"name": "total", "from": "[Total]"}], "grain": [], "slicers": [],
           "tables": {"sales": {"columns": {"amount": {}, "Unit Price": {}}}, "store": {"columns": {"region": {}}}}}


def problems(sql) -> str:
    return " | ".join(ai_check.read_sql(sql, REQUEST))


@pytest.mark.parametrize("sql", [
    'SELECT SUM(sales.amount) AS "total" FROM sales',
    'select sum(s."Unit Price") as "total" from sales as s',
    'SELECT COUNT(*) AS "total" FROM sales WHERE sales.amount IS DISTINCT FROM 3 AND sales.amount <> 2',
    'SELECT SUM(sales.amount) AS "total" FROM sales CROSS JOIN store WHERE store.region IN (\'O\'\'Neil; -- x\')',
])
def test_normal_sql_is_allowed(sql):
    assert problems(sql) == ""


@pytest.mark.parametrize("sql, why", [
    ('SELECT 1 AS "total"; DROP TABLE sales', "';' is not allowed"),
    ('SELECT 1 AS "total" -- hidden', "comments"),
    ("WITH RECURSIVE r AS (SELECT 1 AS n) SELECT n AS \"total\" FROM r", "RECURSIVE"),
    ('WITH x AS (SELECT 1 AS n) INSERT INTO sales SELECT n AS "total" FROM x', "INSERT"),
    ('SELECT 1 AS "total" FROM information_schema.tables', "only the request's tables"),
    ('SELECT 1 AS "total" FROM sales.store', "only the request's tables"),
    ('SELECT (SELECT 1 IS NOT DISTINCT FROM secret) AS "total"', "secret"),
    ('SELECT 1 AS "total", 2 AS secret FROM sales JOIN secret ON TRUE', "JOIN secret"),
    ('SELECT getenv(\'PATH\') AS "total" FROM sales', "getenv"),
    ('SELECT $1 AS "total" FROM sales', "'$' is not allowed"),
    ('SELECT sales.region AS "total" FROM sales CROSS JOIN store', "sales has no column region"),
    ('SELECT 1 AS "total" FROM sales WHERE {{other}}', "unknown marker {{other}}"),
    ('SELECT SUM(sales.amount) AS "total" FROM sales)', "a ) without its ("),
    ('SELECT (1 AS "total" FROM sales', "a ( without its )"),
    (None, "no SQL"), (["SELECT 1"], "no SQL"), ("SELECT " + "1" * 30_000, "longer than"),
])
def test_anything_not_on_the_list_is_refused(sql, why):
    assert why in problems(sql)


def test_missing_slicer_marker_is_refused_even_when_no_group_would_show_it():
    request = {**REQUEST, "slicers": [{"marker": "{{store_region}}", "column": "store.region"}]}  # a card: no groups
    assert "slicer marker {{store_region}} is missing" in " ".join(
        ai_check.read_sql('SELECT SUM(sales.amount) AS "total" FROM sales', request))


def test_visual_filter_must_be_applied():
    visual = {"group_by": [["store", "region"]], "filters": [{"table": "store", "column": "region", "values": ["West"]}]}
    assert ai_check.check_filters([("WEST", 1)], {"visual": visual}) == []  # upper/lower case is the same in Power BI
    assert "store[region]" in ai_check.check_filters([("West", 1), ("East", 2)], {"visual": visual})[0]


def test_duckdb_is_cut_off_from_files_after_loading(tmp_path):
    (tmp_path / "sales.csv").write_text("amount\n1\n", encoding="utf-8")
    con = ai_check.connect(tmp_path)
    assert con.execute("SELECT amount FROM sales").fetchall() == [(1,)]
    for sql in (f"SELECT * FROM read_csv_auto('{(tmp_path / 'sales.csv').as_posix()}')", "SET enable_external_access = true"):
        with pytest.raises(Exception, match="(?i)disabled|locked|permission|cannot"):
            con.execute(sql)
