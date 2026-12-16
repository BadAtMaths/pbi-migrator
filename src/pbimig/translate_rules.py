"""Phase 3 script: translate every visual with the DAX rule library (rules before AI).

    uv run pbimig translate-rules [--parsed parsed] [--out output]

Reads parsed/model.json, report.json, dependencies.json. Writes (deterministic, LF):
    output/app/sql/<page>_<visual>.sql     one query per visual the rules translated (+ slicer option lists)
    output/translations.json               status per visual and per in-scope measure, with reasons
    output/model/batch_NN.request.json     visuals left for the calc-translator (AI), 15 per batch (see ai_request.py);
                                           its answers come back through merge-translations
SQL uses model names; check-fields maps them to Snowflake names later. SQL comments contain ids only,
never report text (report text is untrusted).
"""

import json
import logging
import re
from pathlib import Path

from pbimig import trace
from pbimig.ai_request import build_request
from pbimig.check_fields import needed_fields
from pbimig.dax_rules import translate_visual
from pbimig.dax_rules.blocked import blocked_in_chain
from pbimig.dax_rules.query import parameter_specs, slicer_options_query
from pbimig.dax_rules.to_sql import NoRule

log = logging.getLogger(__name__)
BATCH_SIZE = 15


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_json(path: Path, obj) -> None:
    write(path, json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def literal_value(value: str):
    """PBIR literal -> Python value: 'West' -> West, 5L -> 5, 2.5D / 2.5M -> 2.5."""
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+L", value):
        return int(value[:-1])
    if re.fullmatch(r"-?\d+(\.\d+)?[DM]", value):
        return float(value[:-1])
    raise NoRule(f"filter literal {value!r} not handled")


def filter_to_request(f: dict) -> dict | None:
    """A PBIR filter -> {"table", "column", "values"}; None if nothing is selected (no effect)."""
    if not f.get("filter"):
        return None
    field = f.get("field") or {}
    if f.get("type") != "Categorical" or field.get("kind") != "column":
        raise NoRule(f"{f.get('type')} filter on {field.get('kind')} not handled")
    where = f["filter"].get("Where", [])
    condition = where[0].get("Condition", {}) if len(where) == 1 else {}
    if "In" not in condition or len(condition["In"].get("Expressions", [])) != 1:
        raise NoRule("only 'is one of' (In) filters are handled")
    values = [literal_value(row[0]["Literal"]["Value"]) for row in condition["In"].get("Values", [])
              if len(row) == 1 and "Literal" in row[0]]
    if not values:
        raise NoRule("filter values not handled")
    return {"table": field["table"], "column": field["name"], "values": values}


def visual_parts(visual: dict, page: dict, report: dict, slicer_columns: list) -> tuple[dict, list[str]]:
    """(the visual as a request, why the rules cannot take it). What the rules do not handle is kept as it is in
    other_fields / other_filters, for the AI translator."""
    group_by, values, other_fields, filters, other_filters, reasons = [], [], [], [], [], []
    for f in visual["fields"]:
        if f["kind"] == "column" and [f["table"], f["name"]] not in group_by:
            group_by.append([f["table"], f["name"]])
        elif f["kind"] == "measure" and f["name"] not in values:
            values.append(f["name"])
        elif f["kind"] in ("aggregation", "hierarchy_level"):
            other_fields.append(f)
            reasons.append(f"{f['kind']} field {f['table']}[{f['name']}] not handled")
    for f in visual["filters"] + page["filters"] + report["report_filters"]:
        try:
            parsed = filter_to_request(f)
        except NoRule as exc:
            other_filters.append(f)
            reasons.append(str(exc))
            continue
        if parsed:
            filters.append(parsed)
    # A slicer also filters a visual grouped by the same column (selecting West leaves only the West bar).
    return {"group_by": group_by, "values": values, "filters": filters, "parameters": slicer_columns,
            "other_fields": other_fields, "other_filters": other_filters}, reasons


def visual_request(visual: dict, page: dict, report: dict, base: dict, slicer_columns: list) -> dict:
    parts, reasons = visual_parts(visual, page, report, slicer_columns)
    if reasons:
        raise NoRule(reasons[0])
    return {**base, "visual": {k: v for k, v in parts.items() if not k.startswith("other_")}}


def slicer_columns_for(visual: dict, page: dict, slicers: list[dict]) -> list[list[str]]:
    """Slicers on this page filter this visual unless "Edit interactions" set them to None (NoFilter)."""
    no_filter = {i["source"] for i in page.get("interactions", [])
                 if i["target"] == visual["id"] and i["type"] == "NoFilter"}
    others = [s for s in slicers if s["page"] == page["id"] and s["id"] != visual["id"] and s["id"] not in no_filter]
    return [list(c) for c in sorted({(f["table"], f["name"]) for s in others for f in s["fields"]
                                     if f["kind"] == "column"})]


def load_parsed(parsed_dir: Path) -> dict:
    """The parsed report, plus `base`: the part of a request that is the same for every visual."""
    model, report = read(parsed_dir / "model.json"), read(parsed_dir / "report.json")
    return {"model": model, "report": report, "deps": read(parsed_dir / "dependencies.json"),
            "measure_ids": {m["id"]: m["name"] for t in model["tables"] for m in t["measures"]},
            "pages": {p["id"]: p for p in report["pages"]},
            "slicers": [v for v in report["visuals"] if v["visual_type"] == "slicer"],
            "base": {"measures": {m["name"]: m["expression"] for t in model["tables"] for m in t["measures"]},
                     "columns": {t["name"]: [c["name"] for c in t["columns"]] for t in model["tables"]},
                     "column_types": {t["name"]: {c["name"]: c["data_type"] for c in t["columns"]}
                                      for t in model["tables"]},
                     "relationships": model["relationships"]}}


def visual_to_request(parsed: dict, visual_id: str, reason: str) -> tuple[dict, dict, list[dict]]:
    """(what the AI gets, the same visual in the rules' format, slicer parameters)."""
    visual = next(v for v in parsed["report"]["visuals"] if v["id"] == visual_id)
    page, deps, base = parsed["pages"][visual["page"]], parsed["deps"], parsed["base"]
    parts, _ = visual_parts(visual, page, parsed["report"], slicer_columns_for(visual, page, parsed["slicers"]))
    rule_request = {**base, "visual": parts}
    _, needed = needed_fields(parsed["model"], deps)  # what check-fields maps to Snowflake: nothing else exists there
    tables = sorted({t for t, _ in needed})
    allowed = {**rule_request, "columns": {t: [c for c in base["columns"][t] if (t, c) in needed] for t in tables},
               "calculated_columns": {c["id"].split(":", 1)[1]: c["expression"] for t in parsed["model"]["tables"]
                                      for c in t["columns"] if c["is_calculated"] and (t["name"], c["name"]) in needed}}
    used = measure_closure(deps["items"].get(visual_id, {}).get("measures", []), deps)
    dax = {parsed["measure_ids"][m]: base["measures"][parsed["measure_ids"][m]] for m in used}
    return build_request(visual_id, visual["visual_type"], reason, allowed, dax), rule_request, \
        parameter_specs(parts["parameters"], rule_request)


def measure_closure(measure_ids: list[str], deps: dict) -> list[str]:
    seen, todo = set(), list(measure_ids)
    while todo:
        item = todo.pop()
        if item not in seen:
            seen.add(item)
            todo += deps["items"].get(item, {}).get("measures", [])
    return sorted(seen)


def sql_file_name(visual: dict) -> str:
    raw = f"{visual['page'].split(':', 1)[1]}_{visual['id'].split(':', 1)[1]}"
    return re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_") + ".sql"


def translate_one(visual, page, report, base, slicers) -> dict:
    """Return the translations.json entry for one visual (and its SQL text if any)."""
    entry = {"id": visual["id"], "page": page["id"], "visual_type": visual["visual_type"], "sql_file": None,
             "translated_by": "none", "slicer_columns": [], "params": [], "sql": None}
    columns = [f for f in visual["fields"] if f["kind"] == "column"]
    if visual["visual_type"] == "slicer" and len(columns) == 1 and len(visual["fields"]) == 1:
        try:
            sql = slicer_options_query(columns[0]["table"], columns[0]["name"], base["columns"])
        except NoRule as exc:
            return {**entry, "status": "no_rule", "reason": str(exc)}
        return {**entry, "status": "slicer_options", "reason": "distinct values for the slicer", "sql": sql,
                "translated_by": "rule"}
    if not visual["fields"]:
        return {**entry, "status": "no_query", "reason": "visual has no data fields"}
    slicer_cols = slicer_columns_for(visual, page, slicers)
    entry["slicer_columns"] = [f"{t}[{c}]" for t, c in slicer_cols]
    try:
        request = visual_request(visual, page, report, base, slicer_cols)
    except NoRule as exc:
        return {**entry, "status": "no_rule", "reason": str(exc)}
    result = translate_visual(request)
    entry.update(status=result["status"], reason=result["reason"], translated_by=result["translated_by"],
                 sql=result["sql"], params=result["params"], request=request["visual"])
    return entry


def add_query(out_dir: Path, entry: dict, sql: str, made_by: str, manifest: dict) -> None:
    """Write one query file and list it in the manifest the app's data layer reads (templates/data_layer.py)."""
    file_name = sql_file_name(entry)
    entry["sql_file"] = f"app/sql/{file_name}"
    params = ", ".join(p["name"] for p in entry["params"]) or "none"
    header = (f"-- {entry['id']} on {entry['page']}: generated by {made_by}\n"
              f"-- parameters: {params} (rendered by helpers.render, never run this file as is)\n")
    write(out_dir / entry["sql_file"], header + sql + "\n")
    manifest[file_name[:-4]] = {"file": file_name, "visual": entry["id"], "params": entry["params"]}


def translate_all(parsed_dir: Path, out_dir: Path) -> dict:
    parsed = load_parsed(parsed_dir)
    report, deps, base, pages, slicers = (parsed[k] for k in ("report", "deps", "base", "pages", "slicers"))
    visuals = [v for v in report["visuals"] if v["visual_type"] != "group"]

    clean_previous(out_dir)
    entries, manifest = [], {}
    for visual in visuals:
        page = pages[visual["page"]]
        entry = translate_one(visual, page, report, base, slicers)
        entry["measures"] = measure_closure(deps["items"].get(visual["id"], {}).get("measures", []), deps)
        sql = entry.pop("sql")  # the SQL goes into its own file, not into translations.json
        if sql:
            add_query(out_dir, entry, sql, "translate-rules (rule library)", manifest)
        entries.append(entry)
    write_json(out_dir / "app" / "sql" / "queries.json", manifest)

    need_ai = [e for e in entries if e["status"] == "no_rule"]
    for n, start in enumerate(range(0, len(need_ai), BATCH_SIZE), start=1):
        batch = [visual_to_request(parsed, e["id"], e["reason"])[0] for e in need_ai[start:start + BATCH_SIZE]]
        write_json(out_dir / "model" / f"batch_{n:02d}.request.json", batch)

    result = {"visuals": sorted(entries, key=lambda e: e["id"]),
              "measures": measure_statuses(deps, entries, base["measures"], parsed["measure_ids"]),
              "summary": summarize(entries)}
    write_json(out_dir / "translations.json", result)
    emit_routes(Path(parsed_dir).parent, result)
    log.info("translate-rules: %s", result["summary"])
    return result


VISUAL_ROUTE = {"translated": "rule", "slicer_options": "rule", "no_rule": "calc-translator", "blocked": "blocked",
                "no_query": "none"}
MEASURE_ROUTE = {"rule": "rule", "needs_ai": "calc-translator", "blocked": "blocked", "not_queried": "none"}


def emit_routes(folder: Path, result: dict) -> None:
    """The path chosen for each item (rule library, AI translator, blocked) goes into the run's trace."""
    for v in result["visuals"]:
        trace.emit(folder, "route", item=v["id"], choice=VISUAL_ROUTE.get(v["status"], v["status"]),
                   reason=v.get("reason") or v["status"])
    for mid, m in sorted(result["measures"].items()):
        trace.emit(folder, "route", item=mid, choice=MEASURE_ROUTE.get(m["status"], m["status"]),
                   reason=m.get("reason") or m["status"])


def measure_statuses(deps, entries, measures, measure_ids) -> dict:
    statuses = {}
    for mid in deps["in_scope_measures"]:
        users = [e for e in entries if mid in e["measures"]]
        reason = blocked_in_chain(measure_ids[mid], measures)
        if reason:
            statuses[mid] = {"status": "blocked", "reason": reason}
        elif any(e["status"] == "no_rule" for e in users):
            statuses[mid] = {"status": "needs_ai", "reason": "used by a visual the rules could not translate"}
        elif any(e["status"] == "translated" for e in users):
            by_ai = any(e.get("translated_by") == "ai" for e in users)
            statuses[mid] = {"status": "ai" if by_ai else "rule", "reason": None}
        elif any(e["status"] == "blocked" for e in users):  # blocked in every visual that uses it
            statuses[mid] = {"status": "blocked", "reason": next(e["reason"] for e in users if e["status"] == "blocked")}
        else:
            statuses[mid] = {"status": "not_queried", "reason": "used only in filters or by no data visual"}
    return statuses


def summarize(entries) -> dict:
    counts = {}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    dax_visuals = counts.get("translated", 0) + counts.get("no_rule", 0)
    by_rule = sum(e["status"] == "translated" and e.get("translated_by") == "rule" for e in entries)
    return {"visuals_by_status": dict(sorted(counts.items())),
            "rule_share_pct": round(100.0 * by_rule / dax_visuals, 1) if dax_visuals else None,
            "ai_batches": -(-counts.get("no_rule", 0) // BATCH_SIZE)}


def clean_previous(out_dir: Path) -> None:
    """Remove files a previous translate-rules run wrote, so stale queries never survive a re-run."""
    previous = out_dir / "translations.json"
    if previous.exists():
        for e in read(previous).get("visuals", []):
            if e.get("sql_file"):
                (out_dir / e["sql_file"]).unlink(missing_ok=True)
    for old in [*(out_dir / "model").glob("batch_*.request.json"), *(out_dir / "model").glob("batch_*.result.json")]:
        old.unlink()
