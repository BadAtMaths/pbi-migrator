"""Rule library: each rule's SQL is RUN on tiny tables (DuckDB) and must match Power BI's behaviour."""

import pytest

from graders.dax_result_grader import normalize_rows, run_sql
from pbimig.dax_rules import translate_visual
from pbimig.dax_rules.dax_parser import DaxSyntaxError, parse

SALES = {"columns": [["product", "VARCHAR"], ["region", "VARCHAR"], ["store_id", "INTEGER"],
                     ["amount", "DECIMAL(10,2)"], ["cost", "DECIMAL(10,2)"]],
         "rows": [["A", "West", 1, 10.0, 4.0], ["A", "west", 1, 5.0, None], ["B", "East", 2, 20.0, 8.0],
                  ["C", "East", 9, 7.0, 1.0]]}  # store 9 has no store row; "west" lowercase on purpose
STORE = {"columns": [["store_id", "INTEGER"], ["city", "VARCHAR"]], "rows": [[1, "Oslo"], [2, "Rome"]]}
TABLES = {"sales": SALES, "store": STORE}
RELS = [{"from_table": "sales", "from_column": "store_id", "to_table": "store", "to_column": "store_id"}]


def request(measures: dict, values: list, group_by=(), filters=()):
    return {"measures": measures, "columns": {t: [c for c, _ in s["columns"]] for t, s in TABLES.items()},
            "relationships": RELS,
            "visual": {"group_by": [list(g) for g in group_by], "values": values, "filters": list(filters)}}


def rows_of(req) -> list[tuple]:
    result = translate_visual(req)
    assert result["status"] == "translated", result["reason"]
    return normalize_rows(run_sql({"tables": TABLES}, result["sql"]), ordered=False)


def test_parser_precedence_and_names():
    node = parse("1 + 2 * 'Sales Fact'[amount]")
    assert node["op"] == "+" and node["r"]["op"] == "*"
    assert node["r"]["r"] == {"t": "col", "table": "Sales Fact", "name": "amount"}
    assert parse('sales[region] IN {"A", "B"}')["op"] == "IN"
    with pytest.raises(DaxSyntaxError):
        parse("RETURN 1")


def test_blank_plus_number_is_the_number():
    # Product A has a NULL cost row. DAX: BLANK + 5 = 5; plain SQL would give NULL.
    req = request({"Amt": "SUM(sales[amount])", "Cost": "SUM(sales[cost])", "Both": "[Amt] + [Cost]"},
                  ["Both"], group_by=[("sales", "product")])
    assert rows_of(req) == [("A", 19.0), ("B", 28.0), ("C", 8.0)]


def test_text_filters_are_case_insensitive_like_dax():
    req = request({"West": 'CALCULATE(SUM(sales[amount]), sales[region] = "WEST")'}, ["West"])
    assert rows_of(req) == [(15.0,)]  # "West" and "west" both match, as in Power BI


def test_divide_with_alternate_result():
    req = request({"Ratio": "DIVIDE(SUM(sales[cost]), SUM(sales[amount]) - 15, -1)"}, ["Ratio"],
                  group_by=[("sales", "product")])
    assert rows_of(req) == [("A", -1.0), ("B", 1.6), ("C", pytest.approx(-0.125))]


def test_filter_on_dimension_adds_a_left_join_and_unmatched_facts_show_as_blank():
    req = request({"Total": "SUM(sales[amount])"}, ["Total"], group_by=[("store", "city")])
    assert rows_of(req) == [(None, 7.0), ("Oslo", 15.0), ("Rome", 20.0)]  # store 9 -> (Blank)
    req = request({"Oslo Sales": 'CALCULATE(SUM(sales[amount]), store[city] = "Oslo")'}, ["Oslo Sales"],
                  group_by=[("sales", "product")])
    assert rows_of(req) == [("A", 15.0)]  # B and C are BLANK -> hidden


def test_visual_filter_and_countrows_blank():
    req = request({"Orders": "COUNTROWS(sales)", "East Orders": 'CALCULATE(COUNTROWS(sales), sales[region] = "East")'},
                  ["Orders", "East Orders"], group_by=[("sales", "product")],
                  filters=[{"table": "sales", "column": "product", "values": ["a", "B"]}])
    assert rows_of(req) == [("A", 2, None), ("B", 1, 1)]  # COUNTROWS of nothing is BLANK, not 0


@pytest.mark.parametrize("measures, values, group_by, why", [
    ({"M": 'CALCULATE(SUM(sales[amount]), sales[product] = "A")'}, ["M"], [("sales", "product")],
     "overrides the visual's own filter"),
    ({"M": "CALCULATE(SUM(sales[amount]), ALL(store))"}, ["M"], [], "more than one table"),
    ({"M": "SUM(sales[amount]) / SUM(sales[cost])"}, ["M"], [], "no rule for bin"),
    ({"M": "CALCULATE(SUM(sales[amount]), FILTER(sales, sales[amount] > 5))"}, ["M"], [], "not a simple column condition"),
    ({"M": "SUM(sales[amount]) + SUM(store[store_id])"}, ["M"], [], "more than one table"),
    ({"M": "SUM(sales[nope])"}, ["M"], [], "unknown column"),
    ({"M": "[M] + 1"}, ["M"], [], "references itself"),
    ({"M": "IF(SUM(sales[amount]) > 0, 1, 0)"}, ["M"], [], "IF"),
    ({"M": "TOTALYTD(SUM(sales[amount]), sales[region])"}, ["M"], [], "relationship"),  # not a date table
])
def test_unsupported_patterns_are_no_rule_never_a_guess(measures, values, group_by, why):
    result = translate_visual(request(measures, values, group_by=group_by))
    assert result["status"] == "no_rule" and result["sql"] is None
    assert why in result["reason"]


@pytest.mark.parametrize("dax, blocked", [
    ("MAXX(sales, PATHLENGTH(PATH(sales[store_id], sales[store_id])))", True),
    ("SUMX(sales, CALCULATE(SUM(sales[amount]), USERELATIONSHIP(sales[store_id], store[store_id])))", True),
    ("CALCULATE(SUM(sales[amount]), USERELATIONSHIP(sales[store_id], store[store_id]))", False),
    ("SELECTEDMEASURE() * 2", True),
    ('SUM(sales[amount]) // PATH(x) is only mentioned in a comment\n & "NAMEOF( in a string"', False),
])
def test_blocked_list(dax, blocked):
    result = translate_visual(request({"M": dax}, ["M"]))
    assert (result["status"] == "blocked") is blocked
    if blocked:
        assert result["sql"] is None and result["translated_by"] == "none"


def test_blocked_through_a_referenced_measure():
    result = translate_visual(request({"Raw": "SELECTEDMEASURE()", "Shown": "[Raw] * 1"}, ["Shown"]))
    assert result["status"] == "blocked" and "via measure [Raw]" in result["reason"]


def test_reserved_words_are_quoted():
    tables = {"order": {"columns": [["date", "DATE"], ["amount", "DECIMAL(10,2)"]],
                        "rows": [["2025-01-01", 1.0], ["2025-01-01", 2.0]]}}
    req = {"measures": {"Both": "SUM('order'[amount])"}, "columns": {"order": ["date", "amount"]},
           "relationships": [], "visual": {"group_by": [["order", "date"]], "values": ["Both"], "filters": []}}
    result = translate_visual(req)
    assert normalize_rows(run_sql({"tables": tables}, result["sql"]), ordered=True) == [("2025-01-01", 3.0)]


def test_same_request_gives_identical_sql():
    req = request({"Total": "SUM(sales[amount])"}, ["Total"], group_by=[("store", "city")])
    assert translate_visual(req)["sql"] == translate_visual(req)["sql"]
