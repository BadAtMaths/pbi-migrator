"""Grade a DAX -> SQL translation by its RESULT ROWS, not by its text.

Two SQL queries can look different and still be equally correct, so we run both the
expected SQL and the candidate SQL on the case's tiny synthetic tables and compare rows.
DuckDB is used as a stand-in for Snowflake: dataset SQL sticks to the subset both understand.
"""

import datetime
import decimal

import duckdb

DECIMALS = 6  # numbers are compared after rounding, so 0.1 + 0.2 == 0.3


def load_tables(con: duckdb.DuckDBPyConnection, tables: dict) -> None:
    """Create each table from a case: {"name": {"columns": [[col, type], ...], "rows": [[...], ...]}}.

    A calendar table may give "generate_sql" (a DuckDB SELECT) instead of writing hundreds of date rows by hand.
    """
    for name, spec in tables.items():
        cols = ", ".join(f'"{col}" {sql_type}' for col, sql_type in spec["columns"])
        con.execute(f'CREATE TABLE "{name}" ({cols})')
        if spec.get("generate_sql"):
            con.execute(f'INSERT INTO "{name}" {spec["generate_sql"]}')
        if spec.get("rows"):
            marks = ", ".join("?" for _ in spec["columns"])
            con.executemany(f'INSERT INTO "{name}" VALUES ({marks})', spec["rows"])


def normalize_value(value):
    """Make values from DuckDB and from JSON comparable (dates -> text, numbers -> rounded float)."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float, decimal.Decimal)):
        return round(float(value), DECIMALS)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return str(value)


def normalize_rows(rows, ordered: bool) -> list[tuple]:
    out = [tuple(normalize_value(v) for v in row) for row in rows]
    if not ordered:
        # Sort with None first and by text, so mixed types never break the sort.
        out.sort(key=lambda row: tuple((v is not None, str(v)) for v in row))
    return out


def run_sql(case: dict, sql: str) -> list[tuple]:
    """Run one query on a fresh in-memory database holding only this case's tables."""
    con = duckdb.connect(":memory:")
    try:
        load_tables(con, case["tables"])
        return con.execute(sql).fetchall()
    finally:
        con.close()


def grade(case: dict, candidate_sql: str | None) -> dict:
    """Pass if candidate_sql returns the same rows as the case's expected_rows."""
    if not candidate_sql or not candidate_sql.strip():
        return {"passed": False, "reason": "no candidate SQL produced"}
    try:
        got = run_sql(case, candidate_sql)
    except duckdb.Error as exc:
        return {"passed": False, "reason": f"candidate SQL failed: {exc}".splitlines()[0][:300]}

    ordered = case.get("ordered", False)
    want = normalize_rows(case["expected_rows"], ordered)
    got = normalize_rows(got, ordered)
    if got == want:
        return {"passed": True, "reason": "result rows match"}
    if len(got) != len(want):
        return {"passed": False, "reason": f"row count differs: expected {len(want)}, got {len(got)}"}
    for i, (w, g) in enumerate(zip(want, got)):
        if w != g:
            return {"passed": False, "reason": f"row {i} differs: expected {w}, got {g}"}
    return {"passed": False, "reason": "rows differ"}  # not reachable; kept for safety
