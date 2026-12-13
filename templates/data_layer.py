"""The ONLY place a generated app reads data. Pages call run_query(name, selections) and never write SQL.

Cutover (phase 5) changes MODE below and nothing else: pages stay identical (CLAUDE.md practice 8).
    prototype_synthetic: local DuckDB over synthetic/<table>.csv (no Snowflake access)
    real:                Snowflake through the app's Snowpark session, read-only queries. Each query gets the
                         table definitions of real_sources.sql in front (Power BI names -> Snowflake objects).
"""

import json
from pathlib import Path

from helpers import add_sources, render

MODE = "prototype_synthetic"
APP_DIR = Path(__file__).resolve().parent


def load_manifest() -> dict:
    return json.loads((APP_DIR / "sql" / "queries.json").read_text(encoding="utf-8"))


def prepare(name: str, selections: dict | None = None, mode: str | None = None) -> tuple[str, list]:
    """SQL text + bound values for one generated query, in the given mode (default: MODE)."""
    spec = load_manifest()[name]
    sql, binds = render((APP_DIR / "sql" / spec["file"]).read_text(encoding="utf-8"), spec["params"],
                        selections or {})
    if (mode or MODE) == "real":
        sources = APP_DIR / "real_sources.sql"
        if not sources.is_file():
            raise FileNotFoundError("real_sources.sql is missing: run `pbimig check-fields` in real mode first")
        sql = add_sources(sql, sources.read_text(encoding="utf-8"))
    return sql, binds


def synthetic_connection():
    """DuckDB with one view per synthetic CSV file (table name = file name)."""
    import duckdb

    con = duckdb.connect(":memory:")
    for csv in sorted((APP_DIR / "synthetic").glob("*.csv")):
        view = '"' + csv.stem.replace('"', '""') + '"'
        path = str(csv).replace("'", "''")
        con.execute(f"CREATE VIEW {view} AS SELECT * FROM read_csv_auto('{path}')")
    return con


def run_query(name: str, selections: dict | None = None):
    """Run a generated query and return a pandas DataFrame."""
    sql, binds = prepare(name, selections)
    if MODE == "real":
        from snowflake.snowpark.context import get_active_session

        return get_active_session().sql(sql, params=binds).to_pandas()
    if MODE == "prototype_synthetic":
        return synthetic_connection().execute(sql, binds).df()
    raise ValueError(f"unknown MODE {MODE!r}")
