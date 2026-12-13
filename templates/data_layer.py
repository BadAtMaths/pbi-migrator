"""The ONLY place a generated app reads data. Pages call query(name, selections) and never write SQL.

Cutover (phase 5) changes MODE below and nothing else: pages stay identical (CLAUDE.md practice 8).
    prototype_synthetic: local DuckDB over synthetic/<table>.csv (no Snowflake access)
    real:                Snowflake, read-only queries. Each query gets the table definitions of real_sources.sql
                         in front (Power BI names -> Snowflake objects).
RIGHTS_MODEL is written by build-pages from policy.yaml (deploy.rights_model):
    caller: queries run as the viewer (restricted caller's rights), so Snowflake row access policies apply.
            Needs the container runtime and Streamlit >= 1.53.1 (pbimig deploy sets both up).
    owner:  queries run as the app owner. Refused by policy for reports with RLS.
Results are cached per viewer session (scope="session"), never shared between viewers (practice 26).
"""

import json
from pathlib import Path

from helpers import add_sources, render

MODE = "prototype_synthetic"
RIGHTS_MODEL = "caller"
CACHE_TTL_S = 600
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


def real_session():
    """The Snowpark session for real mode, with the rights model the policy approved."""
    if RIGHTS_MODEL == "caller":
        import streamlit as st

        return st.connection("snowflake-callers-rights").session()
    if RIGHTS_MODEL == "owner":
        from snowflake.snowpark.context import get_active_session

        return get_active_session()
    raise ValueError(f"unknown RIGHTS_MODEL {RIGHTS_MODEL!r}")


def open_connection() -> None:
    """Called at the top of streamlit_app.py: Snowflake wants the caller's rights connection created there."""
    if MODE == "real":
        real_session()


def run_query(name: str, selections: dict | None = None):
    """Run a generated query (no cache) and return a pandas DataFrame."""
    sql, binds = prepare(name, selections)
    if MODE == "real":
        return real_session().sql(sql, params=binds).to_pandas()
    if MODE == "prototype_synthetic":
        return synthetic_connection().execute(sql, binds).df()
    raise ValueError(f"unknown MODE {MODE!r}")


_cached = None


def query(name: str, selections: dict | None = None):
    """What pages call: run_query, cached per viewer session."""
    global _cached
    if _cached is None:
        import streamlit as st

        _cached = st.cache_data(scope="session", ttl=CACHE_TTL_S, show_spinner=False)(run_query)
    return _cached(name, selections or {})
