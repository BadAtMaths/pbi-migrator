"""build-pages + the app templates. The fixture app is also run end to end in the evals (l0_app_runs)."""

import ast
import json
import shutil
from pathlib import Path

import pytest
import yaml

from graders.app_grader import check_app, fresh_app_test, load_fixture_rows
from pbimig import main
from pbimig.build_pages import build_pages, layout_rows
from pbimig.check_fields import run_check_fields
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.synth_data import synth_all
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
ALLOWED_IMPORTS = {"streamlit", "data_layer", "helpers"}


@pytest.fixture(scope="module")
def prepared(tmp_path_factory) -> Path:
    folder = create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    synth_all(folder / "parsed", folder / "output" / "app" / "synthetic")
    return folder


@pytest.fixture
def folder(prepared, tmp_path) -> Path:
    return Path(shutil.copytree(prepared, tmp_path / "tiny"))


def edit_report(folder: Path, change) -> None:
    path = folder / "parsed" / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    change(report)
    path.write_text(json.dumps(report), encoding="utf-8")


def imports(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    return names | {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}


def test_fixture_app(folder):
    result = build_pages(folder)
    assert result["pages"] == ["overview"]
    assert result["summary"] == {"implemented": 4, "partial": 0, "blocked": 0, "out_of_scope": 0}
    app = folder / "output" / "app"
    for name in ("streamlit_app.py", "helpers.py", "data_layer.py", "app_pages/overview.py"):
        assert (app / name).is_file(), name
    assert imports(app / "app_pages" / "overview.py") == ALLOWED_IMPORTS
    assert json.loads((folder / "output" / "pages.json").read_text(encoding="utf-8")) == result


def test_runs_on_synthetic_data(folder):
    build_pages(folder)
    at = fresh_app_test(folder / "output" / "app" / "streamlit_app.py").run()
    assert not at.exception
    assert "made-up data" in at.warning[0].value  # synthetic mode banner
    assert len(at.metric) == 1 and len(at.dataframe) == 1


def test_fixture_numbers_and_slicer(folder):
    build_pages(folder)
    load_fixture_rows(folder, FIXTURE)
    expected = yaml.safe_load((FIXTURE / "expected.yaml").read_text(encoding="utf-8"))["expected_app"]
    assert check_app(folder, expected) == []


def test_report_text_stays_data(folder):
    evil = "x')\nimport os\nos.system('echo pwned')  # \"\"\""
    edit_report(folder, lambda r: [r["pages"][0].update(display_name=evil),
                                   *[v.update(title=evil) for v in r["visuals"]]])
    build_pages(folder)
    page = folder / "output" / "app" / "app_pages" / "overview.py"
    assert imports(page) == ALLOWED_IMPORTS and imports(folder / "output" / "app" / "streamlit_app.py") <= ALLOWED_IMPORTS
    calls = {n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
             for n in ast.walk(ast.parse(page.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)}
    assert "system" not in calls
    at = fresh_app_test(folder / "output" / "app" / "streamlit_app.py").run()
    assert not at.exception and at.header[0].value == evil  # shown as text, exactly


def test_statuses_for_unmapped_decorative_untranslated_and_out_of_scope(folder):
    def change(report):
        types = {"visual:bar01": "funnel", "visual:table01": "textbox"}
        for v in report["visuals"]:
            v["visual_type"] = types.get(v["id"], v["visual_type"])
        report["pages"].append({**report["pages"][0], "id": "page:details", "name": "details",
                                "display_name": "Details", "order": 1, "visuals": []})
    edit_report(folder, change)
    queries = folder / "output" / "app" / "sql" / "queries.json"
    q = json.loads(queries.read_text(encoding="utf-8"))
    del q["overview_card01"]
    queries.write_text(json.dumps(q), encoding="utf-8")
    config = folder / "input" / "migration_config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace("pages: all", "pages: [Overview]"), encoding="utf-8")
    result = build_pages(folder)
    v = result["visuals"]
    assert (v["visual:bar01"]["kind"], v["visual:bar01"]["status"]) == ("table", "partial")
    assert "no chart mapping for funnel" in v["visual:bar01"]["reason"]
    assert (v["visual:table01"]["kind"], v["visual:table01"]["status"]) == ("skip", "partial")
    assert v["visual:card01"]["status"] == "blocked" and "no query yet" in v["visual:card01"]["reason"]
    assert result["pages"] == ["overview"]  # details is out of scope
    at = fresh_app_test(folder / "output" / "app" / "streamlit_app.py").run()
    assert not at.exception and "not migrated yet" in at.info[0].value


def test_keeps_mode_and_takes_rights_model_from_policy(folder):
    build_pages(folder)
    layer = folder / "output" / "app" / "data_layer.py"
    layer.write_text(layer.read_text(encoding="utf-8").replace('MODE = "prototype_synthetic"', 'MODE = "real"'),
                     encoding="utf-8")
    policy = folder / "policy.yaml"
    data = yaml.safe_load(policy.read_text(encoding="utf-8"))
    data["deploy"]["rights_model"] = "owner"
    policy.write_text(yaml.safe_dump(data), encoding="utf-8")
    build_pages(folder)
    text = layer.read_text(encoding="utf-8")
    assert 'MODE = "real"' in text and 'RIGHTS_MODEL = "owner"' in text


def test_layout_rows():
    def v(i, x, y, w=100, h=100):
        return {"id": i, "position": {"x": x, "y": y, "width": w, "height": h}}
    rows = layout_rows([v("c", 0, 300), v("b", 200, 10), v("a", 0, 0), v("d", 500, 150, h=50)])
    assert [[x["id"] for x in r] for r in rows] == [["a", "b"], ["d"], ["c"]]


def test_banner_disappears_only_when_verified(tmp_path):
    from streamlit.testing.v1 import AppTest

    script = (f"import sys\nsys.path.insert(0, {str(ROOT / 'templates')!r})\nfrom helpers import show_banner\n"
              f"show_banner('real', {str(tmp_path / 'parity.json')!r})\n")
    assert "not yet verified" in AppTest.from_string(script).run().warning[0].value
    (tmp_path / "parity.json").write_text(json.dumps({"verified": False}), encoding="utf-8")
    assert len(AppTest.from_string(script).run().warning) == 1
    (tmp_path / "parity.json").write_text(json.dumps({"verified": True}), encoding="utf-8")
    assert len(AppTest.from_string(script).run().warning) == 0


def test_cli(folder, tmp_path):
    assert main(["build-pages", "--folder", str(folder)]) == 0
    assert main(["build-pages", "--folder", str(tmp_path)]) == 2
