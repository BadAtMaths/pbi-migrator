"""merge-translations: check the AI translator's answers and let only the good ones into the app (phase 3).

    uv run pbimig merge-translations [--folder .]

Per batch the AI reads output/model/batch_NN.request.json and writes output/model/batch_NN.result.json:
    [{"visual": "visual:a1", "status": "translated", "sql": "SELECT ...", "reason": null},
     {"visual": "visual:b2", "status": "blocked",    "sql": null, "reason": "why it cannot be done"}]
Each answer ends in one of three ways:
    translated   ai_check found nothing: the SQL goes to output/app/sql/ like a rule's query (translated_by: ai)
    blocked      the AI says it cannot be done: recorded with its reason
    rejected     the visual stays in the request file, now with "problems" and "previous_sql", for the next try
The request is built again from parsed/ for the check; the file the AI saw is never trusted.
Writes logs/merge_translations.json. Exit 0 = every visual is settled, 1 = some wait for another try, 2 = cannot check.

    uv run pbimig check-translations [--folder .]

The same checks without changing any file: the translator runs it on its own answer before it hands it in.
"""

import importlib.util
import json
import logging
import tempfile
from pathlib import Path

from pbimig import ai_check, report_map
from pbimig.reconcile import load_helpers
from pbimig.synth_data import SynthError, synth_all
from pbimig.translate_rules import (add_query, load_parsed, measure_statuses, read, summarize, visual_to_request,
                                    write_json)
from pbimig.yaml_rules import InputError

log = logging.getLogger(__name__)
NO_DUCKDB = "the duckdb package is not installed here: AI-written SQL cannot be tried out, so it is not accepted"


def can_check() -> bool:
    return importlib.util.find_spec("duckdb") is not None


def read_answers(path: Path) -> tuple[dict, str | None]:
    """{visual id: answer}, problem with the file itself. The file is AI output: expect anything."""
    if not path.is_file():
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}, f"{path.name} is not valid JSON: write only the JSON list, no other text"
    items = data if isinstance(data, list) else []
    return {a["visual"]: a for a in items if isinstance(a, dict) and isinstance(a.get("visual"), str)}, None


def judge(answer: dict | None, request: dict, rule_request: dict, params: list, render, con) -> tuple[str, list[str]]:
    """(translated | blocked | rejected, problems)."""
    if answer is None:
        return "rejected", ["no answer for this visual: the file needs one object per visual of the request"]
    if answer.get("status") == "blocked":
        return ("blocked", []) if str(answer.get("reason") or "").strip() else ("rejected", ["blocked needs a reason"])
    if answer.get("status") != "translated":
        return "rejected", ['status must be "translated" or "blocked"']
    problems = ai_check.read_sql(answer.get("sql"), request) or \
        ai_check.try_sql(answer["sql"], request, rule_request, params, render, con)
    return ("rejected" if problems else "translated"), problems


def batch_visuals(batches: list[Path], entries: dict) -> dict[Path, list[str]]:
    """The open visuals of each batch. Which visuals are open comes from translations.json: one that is missing from
    the request files (damaged, or from an older version) joins the last batch instead of being forgotten."""
    left = {v for v, e in entries.items() if e["status"] == "no_rule"}
    found = {}
    for path in batches:
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            items = []
        ids = {i["visual"] for i in items if isinstance(i, dict) and isinstance(i.get("visual"), str)} \
            if isinstance(items, list) else set()
        found[path] = sorted(ids & left)
        left -= ids
    found[batches[-1]] += sorted(left)
    return found


def result_path(request: Path) -> Path:
    return request.with_name(request.name.replace(".request.", ".result."))


def merge_batch(path: Path, visual_ids: list[str], ctx: dict) -> tuple[dict, list[dict]]:
    """Judge one batch: {visual: (outcome, problems)}, and what the AI must try again. Accepted SQL is written here."""
    answers, file_problem = read_answers(result_path(path))
    outcomes, waiting = {}, []
    for visual_id in visual_ids:
        entry = ctx["entries"][visual_id]
        request, rule_request, params = visual_to_request(ctx["parsed"], entry["id"], entry["reason"])
        answer = answers.get(entry["id"])
        outcome, problems = judge(answer, request, rule_request, params, ctx["render"], ctx["con"])
        if answer is None and file_problem:
            problems = [file_problem]
        if ctx["dry_run"]:
            pass
        elif outcome == "translated":
            entry.update(status="translated", translated_by="ai", reason="AI translator, checked by merge-translations",
                         params=params, slicer_columns=[f"{p['table']}[{p['column']}]" for p in params])
            add_query(ctx["output"], entry, answer["sql"].strip(), "the AI translator", ctx["queries"])
        elif outcome == "blocked":
            entry.update(status="blocked", reason="AI translator: " + " ".join(str(answer["reason"]).split())[:300])
        else:
            waiting.append({**request, "problems": problems, "previous_sql": (answer or {}).get("sql")})
        outcomes[entry["id"]] = (outcome, problems)
    return outcomes, waiting


def close_batch(path: Path, waiting: list[dict]) -> None:
    """The request keeps only what is left; the used answers go, so the next try writes a new file."""
    if waiting:
        write_json(path, waiting)
    else:
        path.unlink()
    result_path(path).unlink(missing_ok=True)


def run_merge(folder: Path, dry_run: bool = False) -> dict:
    output = folder / "output"
    batches = sorted((output / "model").glob("batch_*.request.json"))
    missing = [n for n in ("parsed/model.json", "parsed/report.json", "parsed/dependencies.json",
                           "output/translations.json") if not (folder / n).is_file()]
    if missing:
        raise InputError(f"missing {missing} (run `pbimig translate-rules` first)")
    if batches and not can_check():
        raise InputError(NO_DUCKDB)
    translations = read(output / "translations.json")
    parsed = load_parsed(folder / "parsed")
    outcomes, left = {}, {}
    if batches:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                synth_all(folder / "parsed", Path(tmp))
            except SynthError as exc:
                raise InputError(f"no made-up data to check the SQL on: {exc}") from exc
            con = ai_check.connect(Path(tmp))
            ctx = {"entries": {v["id"]: v for v in translations["visuals"]}, "parsed": parsed, "output": output,
                   "dry_run": dry_run,
                   "render": load_helpers(folder).render, "con": con,
                   "queries": read(output / "app" / "sql" / "queries.json")}
            for path, visual_ids in batch_visuals(batches, ctx["entries"]).items():
                done, left[path] = merge_batch(path, visual_ids, ctx)
                outcomes.update(done)
            con.close()
    result = {o: sorted(v for v, (got, _) in outcomes.items() if got == o) for o in ("translated", "blocked", "rejected")}
    result["problems"] = [f"{v}: {p}" for v, (_, problems) in sorted(outcomes.items()) for p in problems]
    result["passed"] = not result["rejected"]
    name = "check-translations" if dry_run else "merge-translations"
    (log.info if result["passed"] else log.error)("%s: %d translated, %d blocked, %d rejected", name,
                                                  *(len(result[o]) for o in ("translated", "blocked", "rejected")))
    for problem in result["problems"]:
        log.error("%s: %s", name, problem[:500])
    if dry_run:
        return result
    if batches:
        translations["measures"] = measure_statuses(parsed["deps"], translations["visuals"], parsed["base"]["measures"],
                                                    parsed["measure_ids"])
        translations["summary"] = summarize(translations["visuals"])
        write_json(output / "app" / "sql" / "queries.json", ctx["queries"])
        write_json(output / "translations.json", translations)
        for path, waiting in left.items():  # only now: after a crash before this line the same merge simply runs again
            close_batch(path, waiting)
        if (output / "report_map.json").is_file():
            report_map.refresh(folder)
    write_json(folder / "logs" / "merge_translations.json", result)
    return result
