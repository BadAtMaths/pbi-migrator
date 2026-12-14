"""Parse a PBIP folder into parsed/*.json. Definitions only: data caches (.pbi/) are never opened.

    uv run pbimig parse [--pbip input/pbip] [--out parsed]

Writes (sorted keys, stable order, no timestamps):
    model.json         tables, columns, measures, partitions/sources, relationships, RLS roles
    report.json        pages, visuals with fields and filters, bookmarks
    dependencies.json  what each measure/visual uses + the in-scope measures (scope lock)
    text_flags.json    report text that looks like instructions to an AI (untrusted data)
    parse_summary.json parse coverage and counts (the phase-1 gate reads this)
"""

import json
import logging
from collections import deque
from pathlib import Path

from pbimig.dax_refs import extract_refs
from pbimig.model_parser import build_model
from pbimig.pbir import build_report
from pbimig import trace
from pbimig.text_flags import sort_flags

log = logging.getLogger(__name__)


class ParseError(Exception):
    """The input cannot be parsed safely; the message says what a human must do."""


def find_definitions(pbip_dir: Path) -> tuple[Path, Path]:
    """Return (semantic model definition dir, report definition dir)."""
    if not pbip_dir.is_dir():
        raise ParseError(f"PBIP folder not found: {pbip_dir}")
    if list(pbip_dir.glob("*.pbix")):
        raise ParseError("Found a .pbix file. Save the report as a Power BI Project (PBIP) instead.")
    models = sorted(pbip_dir.glob("*.SemanticModel"))
    reports = sorted(pbip_dir.glob("*.Report"))
    if len(models) != 1 or len(reports) != 1:
        raise ParseError(f"Expected exactly one *.SemanticModel and one *.Report folder, found "
                         f"{len(models)} and {len(reports)}. (A report on a live/shared model has no SemanticModel.)")
    model_def, report_def = models[0] / "definition", reports[0] / "definition"
    if not model_def.is_dir():
        if (models[0] / "model.bim").exists():
            raise ParseError("Model is saved as model.bim (TMSL). Re-save the PBIP with the TMDL format enabled.")
        raise ParseError(f"No definition/ folder in {models[0].name}.")
    if not report_def.is_dir():
        raise ParseError(f"No definition/ folder in {reports[0].name}: the report uses PBIR-Legacy. "
                         "Re-save with the PBIR format enabled.")
    return model_def, report_def


def resolve(refs: dict, host_table: str | None, measures: dict, columns: dict) -> dict:
    """Turn raw DAX refs into model ids. Measure names are unique in a model; [x] can also be a column of the host table."""
    out = {"measures": set(), "columns": set(), "tables": set(refs["tables"]), "unresolved": set()}
    for table, name in refs["qualified"]:
        if (table, name) in columns:
            out["columns"].add(columns[(table, name)])
        elif name in measures:
            out["measures"].add(measures[name])
        else:
            out["unresolved"].add(f"{table}[{name}]")
    for name in refs["unqualified"]:
        if name in measures:
            out["measures"].add(measures[name])
        elif (host_table, name) in columns:
            out["columns"].add(columns[(host_table, name)])
        else:
            out["unresolved"].add(f"[{name}]")
    return {k: sorted(v) for k, v in out.items()}


def field_ids(field: dict | None, measures: dict, columns: dict) -> dict:
    out = {"measures": [], "columns": [], "unresolved": []}
    if not field:
        return out
    key = (field.get("table"), field.get("name"))
    if field["kind"] == "measure" and field["name"] in measures:
        out["measures"].append(measures[field["name"]])
    elif field["kind"] in ("column", "aggregation") and key in columns:
        out["columns"].append(columns[key])
    elif field["kind"] != "hierarchy_level":
        out["unresolved"].append(f"{key[0]}[{key[1]}]")
    return out


def build_dependencies(model: dict, report: dict) -> dict:
    measures = {m["name"]: m["id"] for t in model["tables"] for m in t["measures"]}
    columns = {(t["name"], c["name"]): c["id"] for t in model["tables"] for c in t["columns"]}
    table_names = [t["name"] for t in model["tables"]]
    items = {}
    for t in model["tables"]:
        for obj in t["measures"] + [c for c in t["columns"] if c["is_calculated"]]:
            items[obj["id"]] = resolve(extract_refs(obj["expression"], table_names), t["name"], measures, columns)

    # Visuals use their fields and their own filters; page and report filters apply to every visual.
    page_filters = {p["id"]: p["filters"] for p in report["pages"]}
    for v in report["visuals"]:
        used = {"measures": set(), "columns": set(), "unresolved": set()}
        for f in v["fields"] + [x["field"] for x in v["filters"] + page_filters.get(v["page"], []) + report["report_filters"]]:
            for k, ids in field_ids(f, measures, columns).items():
                used[k].update(ids)
        items[v["id"]] = {k: sorted(s) for k, s in used.items()}

    # Scope lock: everything reachable from a visual.
    queue = deque(m for v in report["visuals"] for m in items[v["id"]]["measures"] + items[v["id"]]["columns"])
    in_scope = set()
    while queue:
        item = queue.popleft()
        if item in in_scope:
            continue
        in_scope.add(item)
        deps = items.get(item, {})
        queue.extend(deps.get("measures", []) + deps.get("columns", []))
    all_measures = sorted(measures.values())
    return {
        "items": dict(sorted(items.items())),
        "in_scope_measures": sorted(i for i in in_scope if i.startswith("measure:")),
        "in_scope_columns": sorted(i for i in in_scope if i.startswith("column:")),
        "out_of_scope_measures": [m for m in all_measures if m not in in_scope],
        "unresolved": sorted({(item, ref) for item, d in items.items() for ref in d["unresolved"]}),
    }


def coverage_pct(model: dict, report: dict) -> float:
    total = model["coverage"]["declarations"] + report["coverage"]["elements"]
    bad = len(model["coverage"]["unknown"]) + len(report["coverage"]["unknown"])
    return round(100.0 * (total - bad) / total, 1) if total else 0.0


def write_json(path: Path, obj) -> None:
    # newline="\n": identical bytes on Windows and Linux (no CRLF translation).
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def parse(pbip_dir: Path, out_dir: Path) -> dict:
    """Parse one PBIP folder and write parsed/*.json. Returns the summary."""
    model_def, report_def = find_definitions(Path(pbip_dir))
    model = build_model(model_def)
    report = build_report(report_def)
    deps = build_dependencies(model, report)
    flags = sort_flags(model.pop("text_flags") + report.pop("text_flags"))
    summary = {
        "coverage_pct": coverage_pct(model, report),
        "counts": {"tables": len(model["tables"]),
                   "measures": sum(len(t["measures"]) for t in model["tables"]),
                   "relationships": len(model["relationships"]), "roles": len(model["roles"]),
                   "pages": len(report["pages"]), "visuals": len(report["visuals"]),
                   "in_scope_measures": len(deps["in_scope_measures"]),
                   "unresolved_refs": len(deps["unresolved"]), "text_flags": len(flags)},
        "model": model["summary"],
    }
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, obj in [("model.json", model), ("report.json", report), ("dependencies.json", deps),
                      ("text_flags.json", flags), ("parse_summary.json", summary)]:
        write_json(out_dir / name, obj)
    for flag in flags:  # untrusted report text that looks like an instruction: recorded, never followed
        trace.emit(out_dir.parent, "warning", item=flag["item"], text_excerpt=flag["text_excerpt"],
                   action_taken=f"ignored ({flag['rule']} in {flag['field']}): report text is data")
    log.info("parsed %s: coverage %.1f%%, %s", pbip_dir, summary["coverage_pct"], summary["counts"])
    return summary
