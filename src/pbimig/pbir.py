"""Read a PBIR report folder (<name>.Report/definition/) into the dict written to parsed/report.json.

Layout read:  report.json, pages/pages.json, pages/<page>/page.json,
              pages/<page>/visuals/<visual>/visual.json, bookmarks/*.bookmark.json
Ids: page:<name>, visual:<name>, bookmark:<name> (PBIR's own stable names).
"""

import json
from pathlib import Path

from pbimig import text_flags


def read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def source_entity(expr: dict) -> str | None:
    return (expr or {}).get("Expression", {}).get("SourceRef", {}).get("Entity")


def field_ref(field: dict | None) -> dict | None:
    """Describe a PBIR field reference; None if its shape is unknown."""
    if not field:
        return None
    if "Measure" in field:
        m = field["Measure"]
        return {"kind": "measure", "table": source_entity(m), "name": m.get("Property")}
    if "Column" in field:
        c = field["Column"]
        return {"kind": "column", "table": source_entity(c), "name": c.get("Property")}
    if "Aggregation" in field:
        agg = field["Aggregation"]
        col = agg.get("Expression", {}).get("Column", {})
        # Implicit measure (e.g. "Sum of amount"). Function is Power BI's numeric code, kept raw.
        return {"kind": "aggregation", "table": source_entity(col), "name": col.get("Property"),
                "function_code": agg.get("Function")}
    if "HierarchyLevel" in field:
        level = field["HierarchyLevel"]
        hier = level.get("Expression", {}).get("Hierarchy", {})
        return {"kind": "hierarchy_level", "table": source_entity(hier), "hierarchy": hier.get("Hierarchy"),
                "name": level.get("Level")}
    return None


def literal_text(container_objects: dict, key: str) -> str | None:
    """Read a literal text property such as the visual title: 'Sales by Region' -> Sales by Region."""
    try:
        value = container_objects[key][0]["properties"]["text"]["expr"]["Literal"]["Value"]
    except (KeyError, IndexError, TypeError):
        return None
    return value[1:-1].replace("''", "'") if value.startswith("'") and value.endswith("'") else value


def read_filters(obj: dict, unknown: list, where: str) -> list[dict]:
    filters = []
    for f in obj.get("filterConfig", {}).get("filters", []):
        ref = field_ref(f.get("field"))
        if ref is None:
            unknown.append({"where": where, "what": f"filter {f.get('name')} field shape"})
        filters.append({"name": f.get("name"), "type": f.get("type"), "field": ref, "filter": f.get("filter"),
                        "how_created": f.get("howCreated")})
    return sorted(filters, key=lambda x: str(x["name"]))


def read_visual(path: Path, page_id: str, unknown: list) -> dict:
    data = read_json(path)
    name = data.get("name") or path.parent.name
    vid = f"visual:{name}"
    if "visualGroup" in data:
        return {"id": vid, "page": page_id, "visual_type": "group", "title": data["visualGroup"].get("displayName"),
                "position": data.get("position", {}), "fields": [], "filters": [], "parent_group": None}
    visual = data.get("visual")
    if visual is None:
        unknown.append({"where": vid, "what": "visual without 'visual' or 'visualGroup'"})
        visual = {}
    fields = []
    for role, state in sorted(visual.get("query", {}).get("queryState", {}).items()):
        for proj in state.get("projections", []):
            ref = field_ref(proj.get("field"))
            if ref is None:
                unknown.append({"where": vid, "what": f"field shape in role {role}"})
                continue
            fields.append({"role": role, **ref, "query_ref": proj.get("queryRef")})
    return {"id": vid, "page": page_id, "visual_type": visual.get("visualType"),
            "title": literal_text(visual.get("visualContainerObjects", {}), "title"),
            "position": data.get("position", {}), "fields": fields,
            "filters": read_filters(data, unknown, vid), "parent_group": data.get("parentGroupName")}


def build_report(definition_dir: Path) -> dict:
    unknown: list = []
    report_file = definition_dir / "report.json"
    report_json = read_json(report_file) if report_file.exists() else {}
    pages_dir = definition_dir / "pages"
    order = read_json(pages_dir / "pages.json").get("pageOrder", []) if (pages_dir / "pages.json").exists() else []
    pages, visuals = [], []
    for page_file in sorted(pages_dir.glob("*/page.json")):
        page = read_json(page_file)
        name = page.get("name") or page_file.parent.name
        pid = f"page:{name}"
        page_visuals = [read_visual(v, pid, unknown) for v in sorted(page_file.parent.glob("visuals/*/visual.json"))]
        visuals += page_visuals
        pages.append({"id": pid, "name": name, "display_name": page.get("displayName"),
                      "order": order.index(name) if name in order else len(order),
                      "width": page.get("width"), "height": page.get("height"),
                      "binding_type": page.get("pageBinding", {}).get("type"),  # e.g. Drillthrough, Tooltip
                      "visibility": page.get("visibility"),
                      "filters": read_filters(page, unknown, pid),
                      # Edit-interactions settings, e.g. a slicer set to "None" (NoFilter) for one visual.
                      "interactions": sorted(
                          ({"source": f"visual:{i.get('source')}", "target": f"visual:{i.get('target')}",
                            "type": i.get("type")} for i in page.get("visualInteractions", [])),
                          key=lambda i: (i["source"], i["target"])),
                      "visuals": sorted(v["id"] for v in page_visuals)})
    bookmarks = [{"id": f"bookmark:{b.get('name') or p.stem}", "display_name": b.get("displayName")}
                 for p in sorted(definition_dir.glob("bookmarks/*.bookmark.json")) for b in [read_json(p)]]
    report = {"report_filters": read_filters(report_json, unknown, "report"),
              "pages": sorted(pages, key=lambda p: (p["order"], p["id"])),
              "visuals": sorted(visuals, key=lambda v: v["id"]),
              "bookmarks": sorted(bookmarks, key=lambda b: b["id"])}
    report["text_flags"] = report_flags(report)
    report["coverage"] = {"elements": len(pages) + len(visuals) + len(bookmarks),
                          "unknown": sorted(unknown, key=lambda u: (u["where"], u["what"]))}
    return report


def report_flags(report: dict) -> list[dict]:
    flags = []
    for p in report["pages"]:
        flags += text_flags.scan(p["id"], "display_name", p["display_name"])
    for v in report["visuals"]:
        flags += text_flags.scan(v["id"], "title", v["title"])
    for b in report["bookmarks"]:
        flags += text_flags.scan(b["id"], "display_name", b["display_name"])
    return flags
