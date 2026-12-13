"""build-pages: generate the Streamlit app from the report layout and the translated queries (practices 21-23).

    uv run pbimig build-pages [--folder .]

Writes output/app/: streamlit_app.py (navigation + parity banner), app_pages/<page>.py (one per in-scope page),
helpers.py and data_layer.py (from templates/, keeping the MODE already set, RIGHTS_MODEL from policy.yaml),
and output/pages.json: per visual the page, chart kind, status and reason.

Layout: PBIR visuals are grouped into rows by their y position; each row becomes st.columns weighted by the
visuals' widths, left to right. Slicers are drawn first so every visual reads the current selection.
Report text (titles, names) only ever enters the generated code through repr(): it stays data, never code.
"""

import json
import logging
import re
import shutil
from pathlib import Path

import yaml

from pbimig.dax_rules.query import output_name
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
FALLBACK = {"kind": "table", "status": "partial"}
CHART_KINDS = {"bar", "hbar", "line", "area", "pie"}


def read_json(path: Path):
    if not path.is_file():
        raise InputError(f"{path.as_posix()} is missing (run the earlier phases first)")
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def safe_stem(name: str, taken: set) -> str:
    stem = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "page"
    stem = f"p_{stem}" if stem[0].isdigit() else stem
    while stem in taken:
        stem += "_"
    taken.add(stem)
    return stem


def in_scope(page: dict, scope) -> bool:
    return scope == "all" or page["name"] in scope or page.get("display_name") in scope


# ---------- one visual -> one block of code ----------

def column_aliases(fields: list[dict]) -> list[str]:
    """Same names the query builder gives grouped columns (dax_rules/query.py)."""
    cols = [f for f in fields if f["kind"] == "column"]
    names = [f["name"] for f in cols]
    return [f["name"] if names.count(f["name"]) == 1 else f"{f['table']}_{f['name']}" for f in cols]


def visual_block(visual: dict, mapping: dict, query: str | None, params: list[str], translation: dict,
                 slicer_params: dict) -> tuple[str, dict]:
    """(code lines for inside a `with` column, status entry)."""
    kind = mapping["kind"]
    status = {"kind": kind, "status": mapping.get("status", "implemented"), "reason": mapping.get("reason")}
    title = visual.get("title")
    if kind == "skip":  # decorative: nothing to draw, nothing to query
        return "", status
    if query is None:
        reason = f"no query yet: {translation.get('reason') or 'not translated'}"
        return f"not_migrated({title!r}, {reason!r})", {**status, "status": "blocked", "reason": reason}
    picked = "{" + ", ".join(f"{p!r}: selections.get({p!r}, [])" for p in params) + "}"
    data = f"query({query!r}, {picked})" if params else f"query({query!r})"
    measures = [f for f in visual["fields"] if f["kind"] == "measure"]
    ys = [output_name(f["name"]) for f in measures]
    xs = column_aliases(visual["fields"])
    if kind == "slicer":
        field = next((f for f in visual["fields"] if f["kind"] == "column"), None)
        if field is None:
            return "", {**status, "status": "blocked", "reason": "slicer has no column"}
        param = slicer_params.get((field["table"], field["name"])) or \
            re.sub(r"[^a-z0-9]+", "_", f"{field['table']}_{field['name']}".lower()).strip("_")
        label = title or field["name"]
        code = f"selections[{param!r}] = slicer(query({query!r}), {field['name']!r}, {label!r}, key={visual['id']!r})"
        return code, status
    if kind == "metric" and ys:
        reason = status["reason"] or ("card shows the first measure only" if len(ys) > 1 else None)
        return f"metric({data}, {ys[0]!r}, {(title or measures[0]['name'])!r})", \
            {**status, "status": "partial" if reason else status["status"], "reason": reason}
    if kind in CHART_KINDS and xs and ys:
        return f"chart({kind!r}, {data}, {xs[0]!r}, {ys!r}, title={title!r}, height={chart_height(visual)})", status
    if kind != "table":  # a chart without a category axis or measures: show its rows instead
        status = {**status, "kind": "table", "status": "partial", "reason": f"{kind} without axis/measures shown as table"}
    return f"table({data}, title={title!r})", status


def chart_height(visual: dict) -> int:
    """PBIR height in px minus the title line, kept in a readable range."""
    return max(200, min(600, int((visual.get("position") or {}).get("height", 340)) - 40))


def layout_rows(visuals: list[dict]) -> list[list[dict]]:
    """Group visuals into rows: a visual joins the current row if it starts above the row's shortest bottom."""
    def pos(v):
        p = v.get("position") or {}
        return p.get("y", 1e9), p.get("x", 0), p.get("height", 0), p.get("width", 1)
    rows: list[list[dict]] = []
    for v in sorted(visuals, key=lambda v: (pos(v)[0], pos(v)[1], v["id"])):
        if rows and pos(v)[0] < min(pos(r)[0] + pos(r)[2] for r in rows[-1]):
            rows[-1].append(v)
        else:
            rows.append([v])
    return [sorted(r, key=lambda v: (pos(v)[1], v["id"])) for r in rows]


# ---------- files ----------

def page_code(page: dict, rows: list[list[dict]], blocks: dict, slicer_ids: set) -> str:
    lines = [f'"""Generated by pbimig build-pages from the report layout. Do not edit: re-run build-pages."""',
             "import streamlit as st", "",
             "from data_layer import query",
             "from helpers import chart, metric, not_migrated, slicer, table", "",
             f"st.header({(page.get('display_name') or page['name'])!r})",
             "selections = {}"]
    for i, row in enumerate(rows, start=1):
        weights = [max(1, int((v.get("position") or {}).get("width", 1))) for v in row]
        lines.append(f"row{i} = st.columns({weights})")
    placed = [(i, j, v) for i, row in enumerate(rows, start=1) for j, v in enumerate(row)]
    # Slicers first: the visuals below read `selections`. Columns keep their place on screen anyway.
    for i, j, v in sorted(placed, key=lambda t: (t[2]["id"] not in slicer_ids, t[0], t[1])):
        lines += [f"with row{i}[{j}]:", f"    {blocks[v['id']]}"]
    return "\n".join(lines) + "\n"


def app_code(title: str, pages: list[tuple[str, str]]) -> str:
    entries = "\n".join(f"    st.Page({f'app_pages/{stem}.py'!r}, title={label!r}, url_path={stem!r})," for stem, label in pages)
    return "\n".join([
        '"""Entry point. Generated by pbimig build-pages. Do not edit: re-run build-pages."""',
        "import streamlit as st", "",
        "import data_layer",
        "from helpers import show_banner", "",
        f"st.set_page_config(page_title={title!r}, layout=\"wide\")",
        "data_layer.open_connection()  # first, before any page: Snowflake requires it for caller's rights",
        'show_banner(data_layer.MODE, data_layer.APP_DIR / "parity.json")',
        "pages = [", entries, "]",
        "st.navigation(pages).run()", ""])


def data_layer_code(template: str, existing: Path, rights_model: str) -> str:
    """The template, with RIGHTS_MODEL from policy and MODE kept from the current file (cutover sets MODE)."""
    mode = "prototype_synthetic"
    if existing.is_file():
        m = re.search(r'^MODE = "(\w+)"$', existing.read_text(encoding="utf-8"), re.MULTILINE)
        mode = m.group(1) if m else mode
    text = re.sub(r'^MODE = "\w+"$', f'MODE = "{mode}"', template, flags=re.MULTILINE)
    return re.sub(r'^RIGHTS_MODEL = "\w+"$', f'RIGHTS_MODEL = "{rights_model}"', text, flags=re.MULTILINE)


def build_pages(folder: Path) -> dict:
    report = read_json(folder / "parsed" / "report.json")
    translations = {t["id"]: t for t in read_json(folder / "output" / "translations.json")["visuals"]}
    queries = read_json(folder / "output" / "app" / "sql" / "queries.json")
    config = load_yaml(folder / "input" / "migration_config.yaml")
    policy = load_yaml(folder / "policy.yaml")
    templates = folder / "templates"
    visual_map = yaml.safe_load((templates / "visual_map.yaml").read_text(encoding="utf-8"))
    rights_model = (policy.get("deploy") or {}).get("rights_model", "caller")
    app = folder / "output" / "app"

    by_visual = {spec["visual"]: (name, [p["name"] for p in spec["params"]]) for name, spec in sorted(queries.items())}
    slicer_params = {(p["table"], p["column"]): p["name"] for spec in queries.values() for p in spec["params"]}
    visuals = {v["id"]: v for v in report["visuals"] if v["visual_type"] != "group"}
    statuses, nav, taken = {}, [], set()
    shutil.rmtree(app / "app_pages", ignore_errors=True)
    for page in sorted(report["pages"], key=lambda p: (p.get("order", 0), p["id"])):
        page_visuals = [visuals[i] for i in page["visuals"] if i in visuals]
        if not in_scope(page, config["scope"]["pages"]) or page.get("visibility"):
            reason = "page out of scope (migration_config.yaml)" if not in_scope(page, config["scope"]["pages"]) \
                else "on a hidden page (tooltip/drillthrough): not shown"
            status = "out_of_scope" if reason.startswith("page out") else "partial"
            statuses.update({v["id"]: {"page": page["id"], "kind": None, "status": status, "reason": reason}
                             for v in page_visuals})
            continue
        stem = safe_stem(page["name"], taken)
        blocks, shown, slicer_ids = {}, [], set()
        for v in page_visuals:
            mapping = visual_map.get(v["visual_type"]) or \
                {**FALLBACK, "reason": f"no chart mapping for {v['visual_type']}: shown as a table"}
            query, params = by_visual.get(v["id"], (None, []))
            code, status = visual_block(v, mapping, query, params, translations.get(v["id"], {}), slicer_params)
            statuses[v["id"]] = {"page": page["id"], "page_file": f"app_pages/{stem}.py", **status}
            if code:
                blocks[v["id"]] = code
                shown.append(v)
                if mapping["kind"] == "slicer":
                    slicer_ids.add(v["id"])
        write(app / "app_pages" / f"{stem}.py", page_code(page, layout_rows(shown), blocks, slicer_ids))
        nav.append((stem, page.get("display_name") or page["name"]))

    if not nav:
        raise InputError("no page in scope: nothing to build")
    shutil.copy(templates / "helpers.py", app / "helpers.py")
    write(app / "data_layer.py", data_layer_code((templates / "data_layer.py").read_text(encoding="utf-8"),
                                                 app / "data_layer.py", rights_model))
    write(app / "streamlit_app.py", app_code(config.get("report_name") or config["app_name"], nav))
    result = {"pages": [s for s, _ in nav], "visuals": statuses,
              "summary": {s: sum(1 for v in statuses.values() if v["status"] == s)
                          for s in ("implemented", "partial", "blocked", "out_of_scope")}}
    write(folder / "output" / "pages.json", json.dumps(result, indent=2, sort_keys=True) + "\n")
    log.info("build-pages: %d page(s), %s", len(nav), result["summary"])
    return result
