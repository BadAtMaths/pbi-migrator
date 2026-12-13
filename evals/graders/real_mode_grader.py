"""Real mode without Snowflake: does the generated WITH prefix make every query read the Snowflake tables correctly?

Emulation in DuckDB: the synthetic CSVs are loaded under their SNOWFLAKE names (e.g. SALES_DB.MART.SALES with
column AMOUNT, taken from parsed/field_map.json). Each query then runs twice on the same data:
    synthetic mode  model-named views over the CSVs (sales.amount)
    real mode       helpers.add_sources(query) on the Snowflake-named tables only
A query passes when both give the same rows and at least one row.
DuckDB ignores identifier case, so Snowflake's case rules are covered by unit tests, not here.
"""

import json
from pathlib import Path

import duckdb


def csv_view_sql(name: str, csv: Path) -> str:
    path = str(csv).replace("'", "''")  # DDL cannot take bound values
    return f"CREATE VIEW \"{name}\" AS SELECT * FROM read_csv_auto('{path}')"


def snowflake_emulation(app: Path, field_map: dict) -> duckdb.DuckDBPyConnection:
    """One DuckDB catalog per Snowflake database; tables hold the synthetic rows under Snowflake column names."""
    con = duckdb.connect(":memory:")
    by_table: dict = {}
    for col in field_map["columns"].values():
        if col["status"] in ("ok", "unverified") and col["snowflake_table"]:
            by_table.setdefault((col["table"], col["snowflake_table"]), []).append(col)
    for db in sorted({fqn.split(".")[0] for _, fqn in by_table}):
        con.execute(f'ATTACH \':memory:\' AS "{db}"')
    for (table, fqn), cols in sorted(by_table.items()):
        db, schema, name = fqn.split(".")
        con.execute(f'CREATE SCHEMA IF NOT EXISTS "{db}"."{schema}"')
        con.execute(csv_view_sql(f"_csv_{table}", app / "synthetic" / f"{table}.csv"))
        select = ", ".join(f'"{c["column"]}" AS "{c["snowflake_column"]}"' for c in sorted(cols, key=lambda c: c["column"]))
        con.execute(f'CREATE TABLE "{db}"."{schema}"."{name}" AS SELECT {select} FROM "_csv_{table}"')
        con.execute(f'DROP VIEW "_csv_{table}"')  # real mode must not see model-named data
    return con


def grade(folder: Path) -> tuple[float | None, list[str]]:
    """(% of queries whose real-mode result equals the synthetic one, problems)."""
    from helpers import add_sources, render  # templates/ is on sys.path (pytest config / run_evals)

    app = folder / "output" / "app"
    manifest = json.loads((app / "sql" / "queries.json").read_text(encoding="utf-8"))
    if not manifest:
        return None, []
    sources_file = app / "real_sources.sql"
    if not sources_file.is_file():
        return 0.0, ["output/app/real_sources.sql was not written"]
    sources = sources_file.read_text(encoding="utf-8")
    field_map = json.loads((folder / "parsed" / "field_map.json").read_text(encoding="utf-8"))
    real = snowflake_emulation(app, field_map)
    synthetic = duckdb.connect(":memory:")
    for csv in sorted((app / "synthetic").glob("*.csv")):
        synthetic.execute(csv_view_sql(csv.stem, csv))
    ok, problems = 0, []
    for name, spec in sorted(manifest.items()):
        sql, binds = render((app / "sql" / spec["file"]).read_text(encoding="utf-8"), spec["params"], {})
        try:
            expected = synthetic.execute(sql, binds).fetchall()
            got = real.execute(add_sources(sql, sources), binds).fetchall()
        except duckdb.Error as exc:
            problems.append(f"{name}: {exc}")
            continue
        if got == expected and got:
            ok += 1
        else:
            problems.append(f"{name}: real-mode rows differ from synthetic ({len(got)} vs {len(expected)} rows)")
    return 100.0 * ok / len(manifest), problems
