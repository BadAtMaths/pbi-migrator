"""pbimig inventory: the edges the scenario cases (evals/datasets/inventory_cases.jsonl) do not cover."""

import json
import shutil
from pathlib import Path

import pytest

from pbimig import main
from pbimig.inventory import POINTS, find_reports, run_inventory, tier
from pbimig.migration_folder import create_migration

FIXTURE = Path(__file__).parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales"


def test_tier_limits():
    assert [tier(s) for s in (0, 25, 26, 75, 76)] == ["simple", "simple", "medium", "medium", "hard"]


def test_finds_projects_and_lone_pbix_files_but_never_looks_in_caches(tmp_path):
    shutil.copytree(FIXTURE / "pbip", tmp_path / "b" / "sales")
    (tmp_path / "b" / "sales" / ".pbi").mkdir()
    (tmp_path / "b" / "sales" / ".pbi" / "Hidden.pbip").write_text("{}")   # inside a cache: ignored
    (tmp_path / "a.pbix").write_bytes(b"x")                                 # alone: needs a PBIP
    (tmp_path / "b" / "sales" / "TinySales.pbix").write_bytes(b"x")         # next to its PBIP: ignored
    assert [(rid, kind) for rid, _, kind in find_reports(tmp_path)] == [("a.pbix", "pbix"), ("b/sales", "pbip")]


def test_report_names_are_plain_text_in_the_markdown(tmp_path):
    # (Linux also allows | in folder names; Windows does not, so the test uses a backtick.)
    shutil.copytree(FIXTURE / "pbip", tmp_path / "reports" / "sales `rm -rf`")
    run_inventory(tmp_path / "reports", tmp_path / "out")
    markdown = (tmp_path / "out" / "inventory.md").read_text(encoding="utf-8")
    assert "| sales 'rm -rf' | ok | simple | 7 |" in markdown and "`rm" not in markdown


def test_every_score_is_explained_by_its_parts(tmp_path):
    shutil.copytree(FIXTURE / "pbip", tmp_path / "reports" / "sales")
    data = run_inventory(tmp_path / "reports", tmp_path / "out")["reports"][0]
    assert data["score"] == sum(points for _, points in data["score_parts"])
    assert all(reason in POINTS for reason, _ in data["score_parts"])
    saved = json.loads((tmp_path / "out" / "inventory.json").read_text(encoding="utf-8"))
    assert saved["points"] == POINTS and saved["totals"]["simple"] == 1


def test_command_exit_codes(tmp_path):
    shutil.copytree(FIXTURE / "pbip", tmp_path / "ok" / "sales")
    assert main(["inventory", "--root", str(tmp_path / "ok"), "--out", str(tmp_path / "o1")]) == 0
    (tmp_path / "ok" / "old.pbix").write_bytes(b"x")
    assert main(["inventory", "--root", str(tmp_path / "ok"), "--out", str(tmp_path / "o2")]) == 1
    assert main(["inventory", "--root", str(tmp_path / "missing"), "--out", str(tmp_path / "o3")]) == 2
    (tmp_path / "empty").mkdir()
    assert main(["inventory", "--root", str(tmp_path / "empty"), "--out", str(tmp_path / "o4")]) == 1


def test_defaults_scan_a_migration_folder_input(tmp_path, monkeypatch):
    folder = create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path, golden=FIXTURE / "golden")
    monkeypatch.chdir(folder)
    assert main(["inventory"]) == 0
    saved = json.loads((folder / "logs" / "inventory.json").read_text(encoding="utf-8"))
    assert [(r["id"], r["status"], r["tier"]) for r in saved["reports"]] == [(".", "ok", "simple")]


@pytest.mark.parametrize("bad", ["model.bim only", "no report definition"])
def test_old_formats_are_errors_with_the_parser_reason(tmp_path, bad):
    project = tmp_path / "reports" / "sales"
    shutil.copytree(FIXTURE / "pbip", project)
    if bad == "model.bim only":
        shutil.rmtree(project / "TinySales.SemanticModel" / "definition")
        (project / "TinySales.SemanticModel" / "model.bim").write_text("{}")
        expected = "model.bim"
    else:
        shutil.rmtree(project / "TinySales.Report" / "definition")
        expected = "PBIR"
    report = run_inventory(tmp_path / "reports", tmp_path / "out")["reports"][0]
    assert report["status"] == "error" and expected in report["error"] and report["score"] is None
