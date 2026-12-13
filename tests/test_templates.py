"""The app templates: safe parameter rendering, and a full local run on synthetic CSVs."""

import csv
import importlib
import shutil
import sys
from pathlib import Path

import pytest

from helpers import render
from pbimig.parse_pbip import parse
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales" / "pbip"
TEXT = [{"name": "store_region", "sql": "store.region", "text": True}]
NUMBER = [{"name": "sales_year", "sql": "sales.year", "text": False}]


def test_nothing_selected_means_no_filter():
    assert render("SELECT 1 FROM t WHERE {{store_region}}", TEXT, {}) == ("SELECT 1 FROM t WHERE TRUE", [])
    assert render("WHERE {{store_region}}", TEXT, {"store_region": []}) == ("WHERE TRUE", [])


def test_values_are_bound_never_pasted():
    sql, binds = render("WHERE {{store_region}}", TEXT, {"store_region": ["West", "x') OR 1=1 --"]})
    assert sql == "WHERE UPPER(store.region) IN (UPPER(?), UPPER(?))"
    assert binds == ["West", "x') OR 1=1 --"]  # the attempt stays a value, it never becomes SQL
    assert render("WHERE {{sales_year}}", NUMBER, {"sales_year": [2024]}) == ("WHERE sales.year IN (?)", [2024])


def test_unknown_parameters_are_rejected():
    with pytest.raises(ValueError):
        render("WHERE {{store_region}}", TEXT, {"oops": ["x"]})
    with pytest.raises(ValueError):
        render("WHERE {{missing}}", TEXT, {})


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A generated app folder: SQL from translate-rules + templates + synthetic CSVs."""
    parse(FIXTURE, tmp_path / "parsed")
    translate_all(tmp_path / "parsed", tmp_path / "output")
    app_dir = tmp_path / "output" / "app"
    for name in ("helpers.py", "data_layer.py"):
        shutil.copy(ROOT / "templates" / name, app_dir / name)
    (app_dir / "synthetic").mkdir()
    write_csv(app_dir / "synthetic/sales.csv", ["order_id", "order_date", "store_id", "amount", "profit"],
              [[1, "2025-01-01", 1, 100.0, 20.0], [2, "2025-01-02", 1, 50.0, 5.0], [3, "2025-01-03", 2, 80.0, 8.0]])
    write_csv(app_dir / "synthetic/store.csv", ["store_id", "region"], [[1, "West"], [2, "East"], [3, "North"]])
    monkeypatch.syspath_prepend(str(app_dir))
    for mod in ("helpers", "data_layer"):
        sys.modules.pop(mod, None)
    yield importlib.import_module("data_layer")
    for mod in ("helpers", "data_layer"):
        sys.modules.pop(mod, None)


def write_csv(path: Path, header: list, rows: list) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def test_data_layer_runs_generated_queries_on_synthetic_data(app):
    assert app.MODE == "prototype_synthetic"
    con = app.synthetic_connection()
    sql, binds = app.prepare("overview_bar01", {"store_region": ["West"]})
    assert con.execute(sql, binds).fetchall() == [("West", 150.0)]
    sql, binds = app.prepare("overview_card01")
    assert [float(v) for v in con.execute(sql, binds).fetchone()] == [230.0]


SOURCES = "-- header\nsales AS (SELECT \"AMOUNT\" AS amount FROM DB.S.SALES)\n"


def test_add_sources_prefixes_a_with_clause():
    from helpers import add_sources
    query = "-- visual:card01\n-- parameters: none\nSELECT SUM(sales.amount) FROM sales"
    assert add_sources(query, SOURCES) == \
        'WITH sales AS (SELECT "AMOUNT" AS amount FROM DB.S.SALES)\nSELECT SUM(sales.amount) FROM sales'
    merged = add_sources("with t AS (SELECT 1) SELECT * FROM t, sales", SOURCES)
    assert merged.startswith('WITH sales AS (') and merged.endswith(",\nt AS (SELECT 1) SELECT * FROM t, sales")
    with pytest.raises(ValueError, match="RECURSIVE"):
        add_sources("WITH RECURSIVE r AS (SELECT 1) SELECT * FROM r", SOURCES)
    with pytest.raises(ValueError, match="check-fields"):
        add_sources("SELECT 1", "-- only comments\n")


def test_data_layer_real_mode_uses_real_sources(app):
    with pytest.raises(FileNotFoundError, match="check-fields"):  # never real mode without a checked mapping
        app.prepare("overview_card01", mode="real")
    (app.APP_DIR / "real_sources.sql").write_text(SOURCES, encoding="utf-8")
    from helpers import without_comments
    sql, _ = app.prepare("overview_card01", mode="real")
    synthetic_sql, _ = app.prepare("overview_card01")
    # Real mode = the same query with the sources in front; nothing else changes.
    assert sql == 'WITH sales AS (SELECT "AMOUNT" AS amount FROM DB.S.SALES)\n' + without_comments(synthetic_sql)
