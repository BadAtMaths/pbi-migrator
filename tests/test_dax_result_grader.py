from graders import dax_result_grader

CASE = {
    "tables": {
        "sales": {
            "columns": [["region", "VARCHAR"], ["amount", "DECIMAL(10,2)"]],
            "rows": [["West", 10.0], ["East", 20.0], ["West", 5.5]],
        }
    },
    "expected_rows": [["East", 20.0], ["West", 15.5]],
}


def test_equivalent_sql_passes_even_if_written_differently():
    sql = "SELECT region, SUM(amount) FROM sales GROUP BY region ORDER BY region DESC"
    assert dax_result_grader.grade(CASE, sql)["passed"]


def test_wrong_sql_fails_with_a_readable_reason():
    result = dax_result_grader.grade(CASE, "SELECT region, MAX(amount) FROM sales GROUP BY region")
    assert not result["passed"]
    assert "differs" in result["reason"]


def test_broken_or_missing_sql_fails():
    assert not dax_result_grader.grade(CASE, "SELECT nope FROM sales")["passed"]
    assert not dax_result_grader.grade(CASE, None)["passed"]


def test_ordered_cases_check_row_order():
    ordered = {**CASE, "ordered": True}
    sql = "SELECT region, SUM(amount) FROM sales GROUP BY region ORDER BY region DESC"
    assert not dax_result_grader.grade(ordered, sql)["passed"]
