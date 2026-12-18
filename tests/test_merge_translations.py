"""merge-translations: every merge_case, plus crashes, missing DuckDB and what the AI gets to see."""

import json
import shutil
from pathlib import Path

import pytest

from graders import merge_grader
from pbimig import main, merge_translations, run
from pbimig.translate_rules import load_parsed, visual_to_request

CASES = [json.loads(line) for line in (Path(__file__).parents[1] / "evals" / "datasets" / "merge_cases.jsonl")
         .read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return merge_grader.prepare(tmp_path_factory.mktemp("merge"))


@pytest.fixture
def folder(base, tmp_path):
    """A fresh copy with a correct answer ready to merge."""
    shutil.copytree(base, tmp_path / "m")
    (tmp_path / "m/output/model/batch_01.result.json").write_text(merge_grader.answer_text({}), encoding="utf-8")
    return tmp_path / "m"


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_merge_case(case, base, tmp_path):
    result = merge_grader.grade(case, base, tmp_path)
    assert result["passed"], result["reason"]


def test_request_is_complete_and_offers_only_mapped_columns(base):
    [request] = load(base / "output/model/batch_01.request.json")
    assert [c["name"] for c in request["output_columns"]] == ["region", "total_sales", "margin_pct"]
    assert request["measures"] == {"Margin %": "MEDIAN(sales[profit])", "Total Sales": "SUM(sales[amount])"}
    assert request["slicers"] == [{"column": "store.region", "marker": "{{store_region}}"}]
    mapped = {c.split(":", 1)[1] for c in load(base / "parsed/field_map.json")["columns"]}
    assert {f"{t}[{c}]" for t, spec in request["tables"].items() for c in spec["columns"]} <= mapped


def test_editing_the_request_does_not_widen_what_is_allowed(folder):
    path = folder / "output/model/batch_01.request.json"
    request = load(path)
    request[0]["tables"]["payroll"] = {"sql": "payroll", "columns": {"amount": {"sql": "amount"}}}
    path.write_text(json.dumps(request), encoding="utf-8")
    sql = merge_grader.GOOD_SQL.replace("MEDIAN(sales.profit)", "(SELECT MAX(amount) FROM payroll)")
    (folder / "output/model/batch_01.result.json").write_text(
        json.dumps([{"visual": merge_grader.VISUAL, "status": "translated", "sql": sql}]), encoding="utf-8")
    assert main(["merge-translations", "--folder", str(folder)]) == 1
    assert "payroll" not in load(path)[0]["tables"]


def test_a_rule_translated_visual_cannot_be_replaced_through_an_edited_request(folder):
    sql_file = folder / "output/app/sql/overview_card01.sql"
    before = sql_file.read_bytes()
    path = folder / "output/model/batch_01.request.json"
    path.write_text(json.dumps([{"visual": "visual:card01"}]), encoding="utf-8")
    (folder / "output/model/batch_01.result.json").write_text(json.dumps(
        [{"visual": "visual:card01", "status": "blocked", "reason": "I prefer not to"}]), encoding="utf-8")
    main(["merge-translations", "--folder", str(folder)])
    entry = next(v for v in load(folder / "output/translations.json")["visuals"] if v["id"] == "visual:card01")
    assert entry["status"] == "translated" and entry["translated_by"] == "rule" and sql_file.read_bytes() == before


@pytest.mark.parametrize("text", ["[]", "not json", "[1, 2]", "{}"])
def test_a_visual_dropped_from_the_request_file_still_waits(folder, text):
    path = folder / "output/model/batch_01.request.json"
    path.write_text(text, encoding="utf-8")
    (folder / "output/model/batch_01.result.json").unlink()
    assert main(["merge-translations", "--folder", str(folder)]) == 1
    [request] = load(path)
    assert request["visual"] == merge_grader.VISUAL and request["problems"]


def test_measures_say_who_translated_them(folder):
    assert main(["merge-translations", "--folder", str(folder)]) == 0
    translations = load(folder / "output/translations.json")
    assert translations["measures"]["measure:sales[Margin %]"]["status"] == "ai"


def test_crash_before_the_batch_is_closed_loses_nothing(folder, monkeypatch):
    def crash(*_):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(merge_translations, "close_batch", crash)
        with pytest.raises(KeyboardInterrupt):
            merge_translations.run_merge(folder)
    assert merge_translations.run_merge(folder)["passed"]
    entry = next(v for v in load(folder / "output/translations.json")["visuals"] if v["id"] == merge_grader.VISUAL)
    assert entry["status"] == "translated" and (folder / "output" / entry["sql_file"]).is_file()
    assert not list((folder / "output/model").glob("batch_*"))


def test_without_duckdb_nothing_is_accepted_and_no_agent_is_asked(folder, monkeypatch):
    monkeypatch.setattr(merge_translations, "can_check", lambda: False)
    monkeypatch.setattr(run, "can_check", lambda: False)
    before = (folder / "output/translations.json").read_bytes()
    assert main(["merge-translations", "--folder", str(folder)]) == 2
    assert (folder / "output/translations.json").read_bytes() == before
    problem, waiting = run.ai_steps(folder, "translate", None, lambda *_: pytest.fail("agent called"), main)
    assert "duckdb" in problem and not waiting


def test_rerunning_the_rules_drops_old_answers(folder):
    assert main(["translate-rules", "--parsed", str(folder / "parsed"), "--out", str(folder / "output")]) == 0
    assert not (folder / "output/model/batch_01.result.json").exists()


def test_visual_the_rules_cannot_describe_still_gets_a_full_request(base, tmp_path):
    parsed = load_parsed(base / "parsed")
    bar = next(v for v in parsed["report"]["visuals"] if v["id"] == "visual:bar01")
    bar["fields"].append({"kind": "aggregation", "table": "sales", "name": "amount", "function_code": 1, "role": "Y"})
    request, _, _ = visual_to_request(parsed, "visual:bar01", "aggregation")
    assert request["output_columns"][-1] == {"name": "average_of_amount", "from": "average of sales[amount]"}
    assert request["other_fields"][0]["name"] == "amount"


def snapshot(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


@pytest.mark.parametrize("answer", [merge_grader.GOOD_SQL, "SELECT * FROM read_csv('policy.yaml')"])
def test_check_translations_judges_like_the_merge_and_changes_nothing(folder, answer):
    (folder / "output/model/batch_01.result.json").write_text(json.dumps(
        [{"visual": merge_grader.VISUAL, "status": "translated", "sql": answer}]), encoding="utf-8")
    before = snapshot(folder)
    code = main(["check-translations", "--folder", str(folder)])
    assert snapshot(folder) == before
    assert code == main(["merge-translations", "--folder", str(folder)])  # same verdict as the real merge
