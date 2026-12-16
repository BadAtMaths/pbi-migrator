"""report_map: output/report_map.json, one entry per measure, visual, bookmark and RLS role (practices 13, 15).

Written by code from the files the scripts produce, never by hand:
    parsed/*.json + migration_config.yaml   scope, pages, items (pbimig plan, phase 2)
    output/translations.json                how each measure / visual is translated (translate-rules, phase 3)
    output/pages.json                       chart kind, status and reason per visual (build-pages, phase 4)
    existing report_map.json                `reconciled`, which only reconcile sets (phase 6)
`refresh` is re-run by plan, translate-rules and build-pages, so the map always shows the latest facts.
Before translate-rules has run, in-scope items are `blocked` (reason: not translated yet), so no gate can pass
on items nobody has built. A visual whose query is translated counts as implemented until build-pages decides
its chart (it may become `partial`): the translate gate asks only whether the query exists.
Every status change goes into the trace as a `status_change` event.
"""

import json
import logging
from pathlib import Path

from pbimig import trace
from pbimig.build_pages import in_scope
from pbimig.yaml_rules import load_yaml

log = logging.getLogger(__name__)
NOT_TRANSLATED = "not translated yet (translate-rules, phase 3)"
MEASURE_STATUS = {  # translate-rules status -> (report_map status, translated_by, reason when none given)
    "rule": ("implemented", "rule", None),
    "ai": ("implemented", "ai", None),
    "needs_ai": ("blocked", "none", "needs the AI translator (calc-translator, phase 3)"),
    "blocked": ("blocked", "none", "blocked by default"),
    "not_queried": ("partial", "none", "used only in filters or by no data visual"),
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def entry(item_id: str, kind: str, status: str, reason: str | None, translated_by: str, reconciled: str,
          **extra) -> dict:
    return dict(sorted({"id": item_id, "type": kind, "status": status, "reason": reason,
                        "translated_by": translated_by, "reconciled": reconciled, **extra}.items()))


def measure_entries(deps: dict, translations: dict | None) -> list[dict]:
    out = [entry(m, "measure", "out_of_scope", "used by no in-scope visual (scope lock)", "none", "n/a")
           for m in deps["out_of_scope_measures"]]
    done = (translations or {}).get("measures", {})
    for m in deps["in_scope_measures"]:
        if m not in done:
            out.append(entry(m, "measure", "blocked", NOT_TRANSLATED, "none", "n/a"))
            continue
        status, by, default = MEASURE_STATUS.get(done[m]["status"], ("blocked", "none", done[m]["status"]))
        out.append(entry(m, "measure", status, None if status == "implemented" else (done[m]["reason"] or default),
                         by, "n/a"))
    return out


def visual_status(visual: dict, page: dict, scope, translation: dict | None, built: dict | None):
    """(status, reason, translated_by) from the latest phase that decided this visual."""
    if not in_scope(page, scope):
        return "out_of_scope", "page out of scope (migration_config.yaml)", "none"
    if built is not None:
        by = translation.get("translated_by") if translation and built["status"] in ("implemented", "partial") else None
        return built["status"], built.get("reason"), by or "none"
    if page.get("visibility"):
        return "partial", "on a hidden page (tooltip/drillthrough): not shown", "none"
    if translation is None:
        return "blocked", NOT_TRANSLATED, "none"
    if translation["status"] == "blocked":
        return "blocked", translation.get("reason") or "blocked by default", "none"
    if translation["status"] == "no_rule":
        return "blocked", f"needs the AI translator (calc-translator, phase 3): {translation.get('reason')}", "none"
    return "implemented", None, translation.get("translated_by") or "rule"  # query built; page in phase 4


def visual_entries(report: dict, config: dict, translations: dict | None, pages_json: dict | None,
                   reconciled: dict) -> list[dict]:
    pages = {p["id"]: p for p in report["pages"]}
    by_id = {t["id"]: t for t in (translations or {}).get("visuals", [])}
    built = (pages_json or {}).get("visuals", {})
    out = []
    for v in report["visuals"]:
        if v["visual_type"] == "group":
            continue
        t = by_id.get(v["id"])
        status, reason, by = visual_status(v, pages[v["page"]], config["scope"]["pages"], t, built.get(v["id"]))
        sql = (t or {}).get("sql_file")
        if status in ("blocked", "out_of_scope") or not sql:
            rec = "n/a"
        else:
            rec = reconciled.get(v["id"], "not_tested")
        out.append(entry(v["id"], "visual", status, None if status == "implemented" else reason, by, rec,
                         pbir_page=v["page"], visual_type=v["visual_type"],
                         measures=sorted((t or {}).get("measures", [])),
                         query=sql[len("app/"):] if sql and status not in ("blocked", "out_of_scope") else None,
                         streamlit_page=(built.get(v["id"]) or {}).get("page_file")))
    return out


def build(folder: Path) -> list[dict]:
    parsed, output = folder / "parsed", folder / "output"
    report, model, deps = (read_json(parsed / n) for n in ("report.json", "model.json", "dependencies.json"))
    config = load_yaml(folder / "input" / "migration_config.yaml")
    old = read_json(output / "report_map.json") or []
    reconciled = {e["id"]: e["reconciled"] for e in old if e.get("reconciled") in ("pass", "fail")}
    entries = measure_entries(deps, read_json(output / "translations.json"))
    entries += visual_entries(report, config, read_json(output / "translations.json"),
                              read_json(output / "pages.json"), reconciled)
    entries += [entry(b["id"], "bookmark", "blocked", "bookmarks are not migrated yet", "none", "n/a")
                for b in report.get("bookmarks", [])]
    entries += [entry(r["id"], "rls_role", "blocked",
                      "row access policy proposal not generated yet (output/security/)", "none", "n/a")
                for r in model.get("roles", [])]
    return sorted(entries, key=lambda e: e["id"])


def refresh(folder: Path) -> list[dict]:
    """Rebuild output/report_map.json and record every status change in the trace."""
    path = folder / "output" / "report_map.json"
    before = {e["id"]: e["status"] for e in (read_json(path) or [])}
    entries = build(folder)
    for e in entries:
        if before.get(e["id"]) != e["status"]:
            trace.emit(folder, "status_change", item=e["id"], **{"from": before.get(e["id"])}, to=e["status"],
                       reason=e["reason"] or "implemented")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    counts = {s: sum(e["status"] == s for e in entries) for s in ("implemented", "partial", "blocked", "out_of_scope")}
    log.info("report_map: %d items %s", len(entries), counts)
    return entries
