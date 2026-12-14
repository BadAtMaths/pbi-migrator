"""VAR/RETURN and time intelligence rules: each query is RUN on tiny tables (DuckDB).

The dataset cases (evals/datasets/dax_cases.jsonl) cover the main shapes; these tests cover the edges:
slicers, facts outside the calendar, the leap-day rule, real mode, and every "no rule" boundary.
"""

import pytest

from graders.dax_result_grader import normalize_rows, run_sql
from pbimig.dax_rules import translate_visual
from pbimig.dax_rules.dax_parser import DaxSyntaxError, parse
import helpers

CALENDAR = {"columns": [["date_key", "DATE"], ["month_start", "DATE"], ["cal_year", "INTEGER"]],
            "generate_sql": ("SELECT CAST(d AS DATE), CAST(DATE_TRUNC('month', d) AS DATE), CAST(YEAR(d) AS INTEGER) "
                             "FROM range(DATE '2024-01-01', DATE '2026-01-01', INTERVAL 1 DAY) AS t(d)"),
            "rows": []}
SALES = {"columns": [["order_date", "DATE"], ["store_id", "INTEGER"], ["amount", "DECIMAL(10,2)"]],
         "rows": [["2024-02-29", 1, 5.0], ["2024-06-10", 2, 7.0], ["2025-02-10", 1, 8.0], ["2025-06-01", 2, 3.0],
                  ["2023-12-31", 1, 100.0]]}   # the last date is not in the calendar: a "(Blank)" date row
STORE = {"columns": [["store_id", "INTEGER"], ["region", "VARCHAR"]], "rows": [[1, "West"], [2, "East"]]}
TABLES = {"sales": SALES, "dim_date": CALENDAR, "store": STORE}
RELS = [{"from_table": "sales", "from_column": "order_date", "to_table": "dim_date", "to_column": "date_key"},
        {"from_table": "sales", "from_column": "store_id", "to_table": "store", "to_column": "store_id"}]
MEASURES = {"Total Sales": "SUM(sales[amount])",
            "Sales YTD": "TOTALYTD([Total Sales], dim_date[date_key])",
            "Sales PY": "CALCULATE([Total Sales], SAMEPERIODLASTYEAR(dim_date[date_key]))"}


def request(values, group_by=(), measures=None, filters=(), parameters=(), relationships=RELS, types=None):
    req = {"measures": {**MEASURES, **(measures or {})},
           "columns": {t: [c for c, _ in s["columns"]] for t, s in TABLES.items()},
           "relationships": relationships,
           "visual": {"group_by": [list(g) for g in group_by], "values": values, "filters": list(filters),
                      "parameters": [list(p) for p in parameters]}}
    if types:
        req["column_types"] = types
    return req


def translate(req) -> dict:
    result = translate_visual(req)
    assert result["status"] == "translated", result["reason"]
    return result


def rows_of(req, selections=None) -> list[tuple]:
    result = translate(req)
    sql, binds = helpers.render(result["sql"], result["params"], selections or {})
    return normalize_rows(run_sql({"tables": TABLES}, sql_with_binds(sql, binds)), ordered=True)


def sql_with_binds(sql: str, binds: list) -> str:
    """run_sql takes plain SQL: paste the test's own bound values back in (test values only, never user input)."""
    for value in binds:
        sql = sql.replace("?", f"'{value}'" if isinstance(value, str) else str(value), 1)
    return sql


# ---- VAR / RETURN ----

def test_parser_reads_var_blocks_and_scopes_names():
    node = parse("VAR a = 1 VAR b = a + 1 RETURN b * a")
    assert node["t"] == "let" and [name for name, _ in node["vars"]] == ["a", "b"]
    assert node["vars"][1][1]["l"] == {"t": "var", "name": "a"}       # a later VAR sees an earlier one
    assert parse("VAR a = 1 RETURN a + sales")["body"]["r"] == {"t": "table", "name": "sales"}
    for bad in ["VAR a = 1", "VAR = 1 RETURN 1", "RETURN 2"]:
        with pytest.raises(DaxSyntaxError):
            parse(bad)


def test_var_inside_an_iterator_has_no_rule():
    req = request(["X"], measures={"X": "VAR t = [Total Sales] RETURN SUMX(sales, sales[amount] * t)"})
    assert translate_visual(req)["status"] == "no_rule"   # would need a nested aggregate: left to the AI


# ---- time intelligence ----

def test_ytd_and_prior_year_by_year_with_a_fact_outside_the_calendar():
    req = request(["Total Sales", "Sales YTD", "Sales PY"], group_by=[("dim_date", "cal_year")])
    # 2023-12-31 is not in the calendar: Power BI shows it on a (Blank) row, with BLANK time intelligence.
    assert rows_of(req) == [(2024, 12.0, 12.0, None), (2025, 11.0, 11.0, 12.0), (None, 100.0, None, None)]


def test_card_without_a_date_counts_every_fact_but_ytd_uses_the_last_calendar_year():
    assert rows_of(request(["Total Sales", "Sales YTD"])) == [(123.0, 11.0)]


def test_slicers_on_the_date_table_and_on_another_table():
    req = request(["Sales YTD", "Sales PY"], group_by=[("dim_date", "month_start")],
                  parameters=[("dim_date", "cal_year"), ("store", "region")], types={"store": {"region": "string"}})
    names = {p["column"]: p["name"] for p in translate(req)["params"]}
    # Year slicer = 2025 picks the rows, yet Sales PY still reads 2024: a time function replaces date filters.
    # Region slicer = "west" (any case) keeps store 1 only, inside every date map.
    got = rows_of(req, {names["cal_year"]: [2025], names["region"]: ["west"]})
    assert got == [("2025-02-01", 8.0, 5.0)] + [(f"2025-{m:02d}-01", 8.0, None) for m in range(3, 13)]


def test_last_day_of_month_takes_the_rest_of_the_shifted_month():
    # DAX's DATEADD rule: Feb 28 2025 is the last day of February, so its prior period is Feb 28 AND 29 2024.
    # An ordinary day maps to exactly one day: 2025-06-10 -> 2024-06-10, and 2025-03-01 does not get Feb 29.
    req = request(["Sales PY"], group_by=[("dim_date", "date_key")])
    assert rows_of(req) == [("2025-02-28", 5.0), ("2025-06-10", 7.0)]


def test_real_mode_merges_its_sources_into_the_time_query():
    sql = translate(request(["Sales YTD"], group_by=[("dim_date", "cal_year")]))["sql"]
    assert sql.startswith("WITH ctx_dates AS")
    real = helpers.add_sources(sql, "sales_real AS (SELECT 1 AS x)")
    assert real.startswith("WITH sales_real AS (SELECT 1 AS x),\nctx_dates AS")
    assert normalize_rows(run_sql({"tables": TABLES}, real), ordered=True) == [(2024, 12.0), (2025, 11.0)]


@pytest.mark.parametrize("values, group_by, measures, relationships, types, reason", [
    (["X"], [], {"X": 'TOTALYTD([Total Sales], dim_date[date_key], "06-30")'}, RELS, None, "TOTALYTD"),
    (["X"], [], {"X": "CALCULATE([Total Sales], DATESYTD(dim_date[date_key], \"06-30\"))"}, RELS, None, "DATESYTD"),
    (["Sales YTD"], [("store", "region")], None, RELS, None, "outside the date table"),
    (["Sales YTD"], [("dim_date", "cal_year")], None, RELS[1:], None, "active relationship"),
    (["Sales YTD"], [], None, RELS, {"dim_date": {"date_key": "string"}}, "not a date column"),
    (["X"], [], {"X": "CALCULATE([Sales YTD], dim_date[cal_year] = 2024)"}, RELS, None, "date table"),
    (["X"], [], {"X": "TOTALYTD(CALCULATE([Total Sales], dim_date[cal_year] = 2024), dim_date[date_key])"},
     RELS, None, "date table"),
    (["X"], [], {"X": "CALCULATE([Sales YTD], ALL(sales))"}, RELS, None, "ALL"),
])
def test_time_intelligence_outside_the_rules_is_left_to_the_ai(values, group_by, measures, relationships, types, reason):
    result = translate_visual(request(values, group_by, measures, relationships=relationships, types=types))
    assert result["status"] == "no_rule" and reason in result["reason"], result["reason"]
