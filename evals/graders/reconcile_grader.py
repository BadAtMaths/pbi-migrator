"""Reconcile the rule-translated tiny pipeline against golden CSVs, with Snowflake emulated in DuckDB.

A fixture with snowflake_data/<DATABASE.SCHEMA.TABLE>.csv gets those rows loaded under their Snowflake names.
Its golden/ CSVs are hand-computed from the same rows (what Power BI shows), so they are independent of the SQL.
"""

from pathlib import Path

import duckdb


def emulated_snowflake(data_dir: Path):
    """A runner(sql, role) -> (columns, rows) over DuckDB catalogs named like the Snowflake databases."""
    con = duckdb.connect(":memory:")
    for csv in sorted(data_dir.glob("*.csv")):
        db, schema, table = csv.stem.split(".")
        con.execute(f'ATTACH IF NOT EXISTS \':memory:\' AS "{db}"')
        con.execute(f'CREATE SCHEMA IF NOT EXISTS "{db}"."{schema}"')
        path = str(csv).replace("'", "''")
        con.execute(f'CREATE TABLE "{db}"."{schema}"."{table}" AS SELECT * FROM read_csv_auto(\'{path}\')')

    def run(sql: str, role: str | None = None) -> tuple[list[str], list[tuple]]:
        cursor = con.execute(sql)
        return [d[0] for d in cursor.description], cursor.fetchall()
    return run


def grade(folder: Path, fixture: Path) -> tuple[float | None, list[str]]:
    """(reconciliation pass rate %, problems). None when the fixture has no Snowflake rows to emulate."""
    if not (fixture / "snowflake_data").is_dir():
        return None, []
    from pbimig.reconcile import run_reconcile
    result = run_reconcile(folder, runner=emulated_snowflake(fixture / "snowflake_data"))
    problems = [f"{c['file']}: {c['reason']}" for c in result["comparisons"] if c["status"] != "pass"]
    problems += result["problems"]
    return result["pass_rate_pct"] or 0.0, problems
