"""Run a generated app with Streamlit's test runner (AppTest), on the fixture's rows, and check what it shows.

The fixture's snowflake_data/ CSVs (the same rows the golden exports were computed from) replace the synthetic
data, so the numbers on screen can be checked: the card shows the golden total, and picking a slicer value
changes it to the golden filtered total. No browser, no Snowflake.
"""

import json
import shutil
import sys
from pathlib import Path

APP_MODULES = ("data_layer", "helpers")


def load_fixture_rows(folder: Path, fixture: Path) -> None:
    """output/app/synthetic/<table>.csv <- snowflake_data/<DATABASE.SCHEMA.TABLE>.csv (via field_map.json)."""
    field_map = json.loads((folder / "parsed" / "field_map.json").read_text(encoding="utf-8"))
    synthetic = folder / "output" / "app" / "synthetic"
    for old in synthetic.glob("*.csv"):
        old.unlink()
    for table, info in field_map["tables"].items():
        source = fixture / "snowflake_data" / f"{info.get('snowflake')}.csv"
        if source.is_file():
            shutil.copy(source, synthetic / f"{table}.csv")


def fresh_app_test(app_file: Path):
    """AppTest for one app. The app's own modules are dropped first: each app folder has its own copies."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    st.cache_data.clear()  # one process, many apps: never reuse another app's query results
    for name in APP_MODULES:
        sys.modules.pop(name, None)
    app_dir = str(app_file.parent)
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    return AppTest.from_file(str(app_file), default_timeout=60)


def charts(at) -> int:
    return len(at.get("vega_lite_chart"))  # st.altair_chart in Streamlit >= 1.4x


def metric_values(at) -> dict:
    return {m.label: m.value for m in at.metric}


def check_app(folder: Path, expected: dict) -> list[str]:
    """Problems found running the app; [] means it behaves as expected."""
    app_file = folder / "output" / "app" / "streamlit_app.py"
    if not app_file.is_file():
        return ["output/app/streamlit_app.py was not generated"]
    at = fresh_app_test(app_file).run()
    if at.exception:
        return [f"app raised: {at.exception[0].message[:200]}"]
    problems = []
    if expected.get("banner") and not any("verified" in w.value.lower() or "made-up" in w.value.lower()
                                          for w in at.warning):
        problems.append("parity banner missing")
    if metric_values(at) != {k: str(v) for k, v in expected.get("metrics", {}).items()}:
        problems.append(f"metrics {metric_values(at)}, expected {expected.get('metrics')}")
    if charts(at) != expected.get("charts", 0):
        problems.append(f"{charts(at)} charts, expected {expected.get('charts', 0)}")
    if len(at.dataframe) != expected.get("tables", 0):
        problems.append(f"{len(at.dataframe)} tables, expected {expected.get('tables', 0)}")
    slicer = expected.get("slicer")
    if slicer:
        boxes = [m for m in at.multiselect if m.label == slicer["label"]]
        if not boxes:
            return problems + [f"no slicer labelled {slicer['label']}"]
        boxes[0].set_value(slicer["select"])
        at.run()
        if at.exception:
            return problems + [f"app raised after slicer change: {at.exception[0].message[:200]}"]
        if metric_values(at) != {k: str(v) for k, v in slicer["metrics"].items()}:
            problems.append(f"after slicer {slicer['select']}: metrics {metric_values(at)}, expected {slicer['metrics']}")
    return problems


def grade(folder: Path, fixture: Path, expected: dict) -> tuple[float | None, list[str]]:
    """(100 or 0, problems). None when the fixture states no expected_app."""
    if not expected:
        return None, []
    try:
        from pbimig.build_pages import build_pages
    except ImportError as exc:
        return 0.0, [str(exc)]
    build_pages(folder)
    pages = sorted(p.stem for p in (folder / "output" / "app" / "app_pages").glob("*.py"))
    problems = [] if pages == expected.get("pages", pages) else [f"pages {pages}, expected {expected['pages']}"]
    load_fixture_rows(folder, fixture)
    problems += check_app(folder, expected)
    return (0.0 if problems else 100.0), problems
