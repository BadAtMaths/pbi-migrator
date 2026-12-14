"""`pbimig inventory`: scan a folder of Power BI reports and score how hard each one is to migrate.

Runs before migrating (CLAUDE.md practices 4 and 20), on many reports at once or on one migration folder's input/:
    uv run pbimig inventory --root <folder with reports> --out <folder>
writes inventory.json (full detail), inventory.csv (opens in Excel) and inventory.md (readable summary).

Per report it reads the definitions only (never .pbi/ caches, never a .pbix), runs the same parser and DAX rule
library as a real migration in a temporary folder, and records:
  - status: ok | needs_pbip (only a .pbix: re-save as PBIP) | error (the parser could not read it; reason given)
  - flags: risks a human should know about before migrating (RLS, non-Snowflake sources, DirectQuery, ...)
  - score: the sum of the points in POINTS, listed in score_parts so every score can be explained
  - tier: simple / medium / hard from TIERS
Nothing is written inside the scanned folder. Output is sorted, without timestamps: same input, same files.
The points are starting values: adjust them once real reports have been migrated (and say so in the commit).
"""

import csv
import io
import json
import logging
import tempfile
from pathlib import Path

import yaml

from pbimig.parse_pbip import ParseError, parse
from pbimig.plan import clean
from pbimig.translate_rules import translate_all

log = logging.getLogger(__name__)

POINTS = {  # reason -> points (per item where the reason says "each")
    "each visual": 1,
    "each in-scope measure": 1,
    "each visual that needs the AI translator": 3,
    "each blocked in-scope measure": 5,
    "each visual with no chart mapping": 2,
    "each bookmark": 1,
    "each drillthrough page": 2,
    "row-level security": 10,
    "non-Snowflake source": 10,
    "DirectQuery or composite model": 10,
    "heavy Power Query": 5,
    "calculation groups": 10,
    "field parameters": 5,
}
TIERS = [(25, "simple"), (75, "medium")]  # score <= limit -> tier; above the last limit: hard
HEAVY_M_STEPS = 10                         # more Power Query steps than this in one table = heavy
SKIP_DIRS = {".pbi", ".git", "__pycache__"}


def tier(score: int) -> str:
    return next((name for limit, name in TIERS if score <= limit), "hard")


def find_reports(root: Path) -> list[tuple[str, Path, str]]:
    """(id, path, kind) for every PBIP project folder and every .pbix without a PBIP next to it, sorted by id."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
            continue
        if path.suffix.lower() == ".pbip":
            found[path.parent.relative_to(root).as_posix()] = (path.parent, "pbip")
        elif path.suffix.lower() == ".pbix" and not path.with_suffix(".pbip").exists():
            found[rel.as_posix()] = (path, "pbix")
    return [(rid, path, kind) for rid, (path, kind) in sorted(found.items())]


def find_visual_map() -> dict:
    """templates/visual_map.yaml: the migration folder's copy if there is one, else the repo's."""
    for candidate in (Path.cwd() / "templates", Path(__file__).resolve().parents[2] / "templates"):
        if (candidate / "visual_map.yaml").is_file():
            return yaml.safe_load((candidate / "visual_map.yaml").read_text(encoding="utf-8")) or {}
    raise FileNotFoundError("templates/visual_map.yaml not found")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def scan_project(project: Path, visual_map: dict) -> dict:
    """Parse + rule-translate one PBIP project in a temporary folder; return counts, flags and score."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        summary = parse(project, tmp / "parsed")
        translation = translate_all(tmp / "parsed", tmp / "output")
        report = read_json(tmp / "parsed" / "report.json")
    model, counts = summary["model"], summary["counts"]
    visuals_by_status = translation["summary"]["visuals_by_status"]
    blocked_measures = sum(1 for m in translation["measures"].values() if m["status"] == "blocked")
    unmapped = sum(1 for v in report["visuals"] if v["visual_type"] not in visual_map)
    drillthrough = sum(1 for p in report["pages"] if str(p.get("binding_type") or "").lower() == "drillthrough")
    detail = {"pages": counts["pages"], "visuals": counts["visuals"], "measures": counts["measures"],
              "in_scope_measures": counts["in_scope_measures"], "tables": counts["tables"], "roles": counts["roles"],
              "bookmarks": len(report.get("bookmarks", [])), "drillthrough_pages": drillthrough,
              "visuals_needing_ai": visuals_by_status.get("no_rule", 0), "blocked_measures": blocked_measures,
              "unmapped_visuals": unmapped, "max_power_query_steps": model["max_m_steps"]}

    parts = [["each visual", counts["visuals"]], ["each in-scope measure", counts["in_scope_measures"]],
             ["each visual that needs the AI translator", detail["visuals_needing_ai"]],
             ["each blocked in-scope measure", blocked_measures], ["each visual with no chart mapping", unmapped],
             ["each bookmark", detail["bookmarks"]], ["each drillthrough page", drillthrough]]
    flags = []
    risks = [("rls", "row-level security", model["has_rls"]),
             ("directquery", "DirectQuery or composite model", model["has_directquery"]),
             ("heavy_power_query", "heavy Power Query", model["max_m_steps"] > HEAVY_M_STEPS),
             ("calculation_groups", "calculation groups", model["has_calculation_groups"]),
             ("field_parameters", "field parameters", model["has_field_parameters"])]
    for flag, reason, present in risks:
        if present:
            flags.append(flag)
            parts.append([reason, 1])
    if model["is_composite"]:
        flags.append("composite")   # same points as DirectQuery: counted once
    if model["non_snowflake_connectors"]:
        flags += [f"non_snowflake:{c}" for c in model["non_snowflake_connectors"]]
        parts.append(["non-Snowflake source", 1])
    if model.get("has_inline_data"):
        flags.append("inline_data")   # "Enter data" tables: their rows are never copied
    for flag, present in [("needs_ai", detail["visuals_needing_ai"]), ("blocked_items", blocked_measures),
                          ("unmapped_visuals", unmapped), ("suspicious_text", counts["text_flags"]),
                          ("unresolved_references", counts["unresolved_refs"]),
                          ("parse_coverage_below_100", summary["coverage_pct"] < 100)]:
        if present:
            flags.append(flag)
    score_parts = [[reason, n * POINTS[reason]] for reason, n in parts if n]
    score = sum(points for _, points in score_parts)
    return {"status": "ok", "counts": detail, "flags": sorted(flags), "score": score, "tier": tier(score),
            "score_parts": score_parts, "parse_coverage_pct": summary["coverage_pct"],
            "rule_share_pct": translation["summary"]["rule_share_pct"]}


def scan(rid: str, path: Path, kind: str, visual_map: dict) -> dict:
    base = {"id": rid, "name": path.stem if kind == "pbix" else path.name, "counts": {}, "flags": [],
            "score": None, "tier": None, "score_parts": []}
    if kind == "pbix":
        return {**base, "status": "needs_pbip",
                "error": "only a .pbix: open it in Power BI Desktop and save it as a Power BI Project (PBIP)"}
    try:
        return {**base, **scan_project(path, visual_map)}
    except ParseError as exc:
        return {**base, "status": "error", "error": str(exc)}


def write_outputs(out: Path, reports: list[dict]) -> None:
    totals = {name: sum(1 for r in reports if r["tier"] == name) for name in ("simple", "medium", "hard")}
    totals.update({s: sum(1 for r in reports if r["status"] == s) for s in ("needs_pbip", "error")})
    out.mkdir(parents=True, exist_ok=True)
    data = {"points": POINTS, "tiers": {name: limit for limit, name in TIERS}, "heavy_m_steps": HEAVY_M_STEPS,
            "totals": totals, "reports": reports}
    (out / "inventory.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["id", "status", "tier", "score", "visuals", "in_scope_measures", "visuals_needing_ai",
                     "blocked_measures", "flags", "error"])
    for r in reports:
        c = r["counts"]
        writer.writerow([r["id"], r["status"], r["tier"] or "", "" if r["score"] is None else r["score"],
                         c.get("visuals", ""), c.get("in_scope_measures", ""), c.get("visuals_needing_ai", ""),
                         c.get("blocked_measures", ""), " ".join(r["flags"]), r.get("error", "")])
    (out / "inventory.csv").write_text(buffer.getvalue(), encoding="utf-8", newline="\n")

    lines = ["# Report inventory", "",
             f"{len(reports)} report(s): {totals['simple']} simple, {totals['medium']} medium, {totals['hard']} hard, "
             f"{totals['needs_pbip']} need a PBIP re-save, {totals['error']} could not be read.", "",
             "| Report | Status | Tier | Score | Flags | Note |", "|---|---|---|---|---|---|"]
    for r in reports:  # report names and errors are untrusted text: clean() keeps them plain data
        lines.append(f"| {clean(r['id'])} | {r['status']} | {r['tier'] or ''} | "
                     f"{'' if r['score'] is None else r['score']} | {', '.join(r['flags'])} | {clean(r.get('error', ''))} |")
    lines += ["", "Score = sum of points per item (see `points` in inventory.json). "
              f"Tiers: simple <= {TIERS[0][0]}, medium <= {TIERS[1][0]}, hard above.", ""]
    (out / "inventory.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def run_inventory(root: Path, out: Path) -> dict:
    root, out = Path(root), Path(out)
    if not root.is_dir():
        raise FileNotFoundError(f"folder to scan not found: {root}")
    visual_map = find_visual_map()
    reports = [scan(rid, path, kind, visual_map) for rid, path, kind in find_reports(root)]
    write_outputs(out, reports)
    log.info("inventory: %d report(s) in %s -> %s", len(reports), root, out)
    return {"reports": reports}
