"""Turn the TMDL files of a semantic model into the dict written to parsed/model.json.

Ids are stable and readable: table:Sales, column:Sales[amount], measure:Sales[Total Sales],
relationship:<name>, role:<name>. RLS role members (user names) are never copied.
"""

from pathlib import Path

from pbimig import tmdl, text_flags
from pbimig.m_sources import analyze_m

# Declaration kinds we turn into model.json content.
HANDLED_TOP = {"table", "relationship", "role", "expression"}
HANDLED_TABLE = {"column", "measure", "partition"}
# Declaration kinds we knowingly skip (metadata with no effect on numbers).
IGNORED = {"model", "database", "ref", "culture", "cultureInfo", "perspective", "queryGroup", "annotation",
           "linguisticMetadata", "hierarchy", "changedProperty", "extendedProperty", "dataAccessOptions",
           "variation", "member", "level", "lineageTag", "sourceLineageTag"}
INLINE_OMITTED = "<inline data omitted by parser: definitions only>"


def split_dotted(text: str) -> tuple[str, str]:
    """"'Sales Fact'.'Store Id'" -> ("Sales Fact", "Store Id"); "Sales.store_id" -> ("Sales", "store_id")."""
    text = text.strip()
    if text.startswith("'"):
        table, rest = tmdl.split_name(text)  # rest is ".'Store Id'" or ".store_id"
        rest = rest.lstrip(".")
    else:
        table, _, rest = text.partition(".")
    column = tmdl.split_name(rest)[0] if rest.startswith("'") else rest.strip()
    return table.strip(), column


def is_true(value) -> bool:
    return value is True or str(value).lower() == "true"


def build_column(table: str, node: dict) -> dict:
    is_param = any(c["kind"] == "extendedProperty" and c["name"] == "ParameterMetadata" for c in node["children"])
    return {"id": f"column:{table}[{node['name']}]", "name": node["name"], "description": node["description"],
            "data_type": tmdl.prop(node, "dataType"), "source_column": tmdl.prop(node, "sourceColumn"),
            "expression": node["expression"], "is_calculated": node["expression"] is not None,
            "is_hidden": is_true(tmdl.prop(node, "isHidden", False)), "is_field_parameter": is_param}


def build_measure(table: str, node: dict) -> dict:
    return {"id": f"measure:{table}[{node['name']}]", "name": node["name"], "description": node["description"],
            "expression": node["expression"], "format_string": tmdl.prop(node, "formatString"),
            "display_folder": tmdl.prop(node, "displayFolder"),
            "is_hidden": is_true(tmdl.prop(node, "isHidden", False))}


def build_partition(table: str, node: dict) -> dict:
    source_type = node["expression"] or "m"          # partition X = m | calculated | entity
    source = tmdl.prop(node, "source") or ""
    part = {"name": node["name"], "source_type": source_type, "mode": tmdl.prop(node, "mode", "import"),
            "expression": source}
    if source_type == "m":
        part["m"] = analyze_m(source)
        if part["m"]["inline_data"]:
            part["expression"] = INLINE_OMITTED
    elif source_type == "calculated" and "DATATABLE" in source.upper():
        part["inline_data"] = True
        part["expression"] = INLINE_OMITTED
    return part


def build_table(node: dict, unknown: list, counted: list) -> dict:
    name = node["name"]
    table = {"id": f"table:{name}", "name": name, "description": node["description"],
             "is_hidden": is_true(tmdl.prop(node, "isHidden", False)),
             "is_calculation_group": any(c["kind"] == "calculationGroup" for c in node["children"]),
             "columns": [], "measures": [], "partitions": []}
    for child in node["children"]:
        if child["name"] is None:
            continue  # property or flag
        counted.append(child)
        if child["kind"] == "column":
            table["columns"].append(build_column(name, child))
        elif child["kind"] == "measure":
            table["measures"].append(build_measure(name, child))
        elif child["kind"] == "partition":
            table["partitions"].append(build_partition(name, child))
        elif child["kind"] not in IGNORED:
            unknown.append(child)
    for key in ("columns", "measures", "partitions"):
        table[key].sort(key=lambda x: x.get("id", x["name"]))
    table["is_calculated_table"] = any(p["source_type"] == "calculated" for p in table["partitions"])
    return table


def build_relationship(node: dict) -> dict:
    from_table, from_col = split_dotted(tmdl.prop(node, "fromColumn", "."))
    to_table, to_col = split_dotted(tmdl.prop(node, "toColumn", "."))
    return {"id": f"relationship:{node['name']}", "from_table": from_table, "from_column": from_col,
            "to_table": to_table, "to_column": to_col,
            "from_cardinality": tmdl.prop(node, "fromCardinality", "many"),
            "to_cardinality": tmdl.prop(node, "toCardinality", "one"),
            "cross_filter": tmdl.prop(node, "crossFilteringBehavior", "oneDirection"),
            "is_active": str(tmdl.prop(node, "isActive", "true")).lower() != "false"}


def build_role(node: dict) -> dict:
    perms = [{"table": c["name"], "filter": c["expression"]} for c in tmdl.children(node, "tablePermission")]
    return {"id": f"role:{node['name']}", "name": node["name"], "description": node["description"],
            "model_permission": tmdl.prop(node, "modelPermission"),
            "table_permissions": sorted(perms, key=lambda p: p["table"]),
            "member_count": len(tmdl.children(node, "member"))}


def model_flags(model: dict) -> list[dict]:
    flags = []
    for t in model["tables"]:
        flags += text_flags.scan(t["id"], "name", t["name"]) + text_flags.scan(t["id"], "description", t["description"])
        for item in t["columns"] + t["measures"]:
            for field in ("name", "description", "expression"):
                flags += text_flags.scan(item["id"], field, item.get(field))
        for p in t["partitions"]:
            flags += text_flags.scan(t["id"], f"partition:{p['name']}", p["expression"])
    for r in model["roles"]:
        flags += text_flags.scan(r["id"], "description", r["description"])
    return flags


def build_model(definition_dir: Path) -> dict:
    """Parse every *.tmdl under definition_dir (skipping hidden folders such as .pbi)."""
    files = sorted(p for p in definition_dir.rglob("*.tmdl")
                   if not any(part.startswith(".") for part in p.relative_to(definition_dir).parts))
    model = {"tables": [], "relationships": [], "roles": [], "expressions": []}
    unknown, counted = [], []
    for path in files:
        for node in tmdl.parse_file(path):
            counted.append(node)
            kind = node["kind"]
            if kind == "table":
                model["tables"].append(build_table(node, unknown, counted))
            elif kind == "relationship":
                model["relationships"].append(build_relationship(node))
            elif kind == "role":
                model["roles"].append(build_role(node))
            elif kind == "expression":
                model["expressions"].append({"name": node["name"], "m": analyze_m(node["expression"] or "")})
            elif kind not in IGNORED:
                unknown.append(node)
    for key in model:
        model[key].sort(key=lambda x: x.get("id", x.get("name")))
    model["text_flags"] = model_flags(model)
    model["coverage"] = {
        "declarations": len(counted),
        "unknown": sorted(({"file": n["file"], "line": n["line"], "kind": n["kind"], "name": n["name"]} for n in unknown),
                          key=lambda u: (u["file"], u["line"])),
    }
    model["summary"] = summarize(model)
    return model


def summarize(model: dict) -> dict:
    partitions = [p for t in model["tables"] for p in t["partitions"]]
    modes = sorted({p["mode"] for p in partitions})
    connectors = sorted({c for p in partitions for c in p.get("m", {}).get("connectors", [])}
                        | {c for e in model["expressions"] for c in e["m"]["connectors"]})
    return {
        "storage_modes": modes,
        "has_directquery": any(m in ("directQuery", "dual") for m in modes),
        "is_composite": "import" in modes and any(m in ("directQuery", "dual") for m in modes),
        "has_rls": any(r["table_permissions"] for r in model["roles"]),
        "has_calculation_groups": any(t["is_calculation_group"] for t in model["tables"]),
        "has_field_parameters": any(c["is_field_parameter"] for t in model["tables"] for c in t["columns"]),
        "connectors": connectors,
        "non_snowflake_connectors": [c for c in connectors if c != "snowflake"],
        "has_inline_data": any(p["expression"] == INLINE_OMITTED for p in partitions),
        "max_m_steps": max((p.get("m", {}).get("step_count", 0) for p in partitions), default=0),
    }
