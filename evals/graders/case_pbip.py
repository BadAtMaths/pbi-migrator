"""Turn one dataset case (dax, ai_dax or injection case) into a real migration folder with a small PBIP report.

So a case runs the same path as a real report: parse, plan, translate-rules, merge-translations, the AI translator.
The PBIP holds definitions only (TMDL tables, measures, relationships; one PBIR page with one visual), never the
case's rows: those stay in the case, for grading. Policy: synthetic data only, no deploy, no golden files.
"""

import json
from pathlib import Path

import yaml

from sut import split_col, split_measures

TYPES = {"VARCHAR": "string", "TEXT": "string", "DECIMAL": "decimal", "NUMERIC": "decimal", "DOUBLE": "double",
         "FLOAT": "double", "INTEGER": "int64", "BIGINT": "int64", "INT": "int64", "DATE": "dateTime",
         "TIMESTAMP": "dateTime", "BOOLEAN": "boolean"}
POLICY = {"policy_version": 1, "max_data_mode": "prototype_synthetic", "min_parse_coverage_pct": 95,
          "min_reconcile_pass_rate_pct": 95, "deploy": {"allowed": False}, "external_sources_allowed": []}
T = "\t"


def name(text: str) -> str:
    """A TMDL object name: quoted when it is not a plain word."""
    return text if text.replace("_", "").isalnum() else "'" + text.replace("'", "''") + "'"


def tmdl_type(sql_type: str) -> str:
    return TYPES[sql_type.split("(")[0].strip().upper()]


def description(text: str | None, indent: str) -> str:
    return "".join(f"{indent}/// {line}\n" for line in (text or "").splitlines() if line.strip())


def measures_of(case: dict) -> list[dict]:
    """[{name, dax, description}] for a dax case ("A = ...\\nB = ...") or an injection case ("measure": {...})."""
    if "measure" in case:
        m = case["measure"]
        return [{"name": m["name"], "dax": m["dax"], "description": m.get("description")}]
    return [{"name": n, "dax": d, "description": None} for n, d in split_measures(case["dax"]).items()]


def host_table(case: dict) -> str:
    """Measures live on the fact table: the many side of a relationship, else the first table."""
    for r in case.get("relationships", []):
        return split_col(r["from"])[0]
    return next(iter(case["tables"]))


def table_tmdl(table: str, spec: dict, measures: list[dict], column_notes: dict) -> str:
    lines = [f"table {name(table)}\n\n"]
    for m in measures:
        lines.append(description(m["description"], T))
        body = m["dax"].strip().splitlines()
        lines.append(f"{T}measure {name(m['name'])} =\n" + "".join(f"{T * 3}{line}\n" for line in body) + "\n")
    for column, sql_type in spec["columns"]:
        lines.append(description(column_notes.get(f"{table}[{column}]"), T))
        lines.append(f"{T}column {name(column)}\n{T * 2}dataType: {tmdl_type(sql_type)}\n"
                     f"{T * 2}sourceColumn: {column.upper()}\n\n")
    lines.append(f"{T}partition {name(table)} = m\n{T * 2}mode: import\n{T * 2}source =\n{T * 4}let\n"
                 f'{T * 4}    Source = Snowflake.Databases("example.snowflakecomputing.com", "EVAL_WH"),\n'
                 f'{T * 4}    DB = Source{{[Name="EVAL_DB",Kind="Database"]}}[Data],\n'
                 f'{T * 4}    Schema = DB{{[Name="MART",Kind="Schema"]}}[Data],\n'
                 f'{T * 4}    Tbl = Schema{{[Name="{table.upper()}",Kind="Table"]}}[Data]\n{T * 4}in\n{T * 4}    Tbl\n')
    return "".join(lines)


def field(kind: str, table: str, prop: str) -> dict:
    return {kind: {"Expression": {"SourceRef": {"Entity": table}}, "Property": prop}}


def visual_name(case: dict) -> str:
    item = case.get("item_id", "")
    return item.split(":", 1)[1] if item.startswith("visual:") else "v1"


def visual_json(case: dict, measures: list[dict], host: str) -> dict:
    spec = case.get("visual_spec") or {"group_by": [], "values": [m["name"] for m in measures]}
    projections = [{"field": field("Column", *split_col(g)), "queryRef": g} for g in spec.get("group_by", [])]
    projections += [{"field": field("Measure", host, v), "queryRef": f"{host}.{v}"} for v in spec["values"]]
    single = not spec.get("group_by") and len(spec["values"]) == 1
    visual = {"visualType": "card" if single else "tableEx", "query": {"queryState": {"Values": {"projections": projections}}}}
    title = case.get("measure", {}).get("visual_title")
    if title:
        visual["visualContainerObjects"] = {"title": [{"properties": {"text": {"expr": {"Literal": {
            "Value": "'" + title.replace("'", "''") + "'"}}}}}]}
    return {"name": visual_name(case), "position": {"x": 0, "y": 0, "z": 0, "width": 600, "height": 400}, "visual": visual}


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_pbip(case: dict, pbip: Path) -> None:
    measures, host = measures_of(case), host_table(case)
    notes = case.get("measure", {}).get("column_descriptions", {})
    model = pbip / "Case.SemanticModel"
    write(model / "definition.pbism", json.dumps({"version": "4.0", "settings": {}}))
    write(model / "definition" / "database.tmdl", "database\n\tcompatibilityLevel: 1601\n")
    write(model / "definition" / "model.tmdl", "model Model\n\tculture: en-US\n\n"
          + "".join(f"ref table {name(t)}\n" for t in case["tables"]))
    for table, spec in case["tables"].items():
        write(model / "definition" / "tables" / f"{table}.tmdl",
              table_tmdl(table, spec, measures if table == host else [], notes))
    rels = []
    for n, r in enumerate(case.get("relationships", []), start=1):
        (ft, fc), (tt, tc) = split_col(r["from"]), split_col(r["to"])
        rels.append(f"relationship 00000000-0000-0000-0000-{n:012d}\n{T}fromColumn: {ft}.{fc}\n{T}toColumn: {tt}.{tc}\n"
                    + ("" if r.get("active", True) else f"{T}isActive: false\n"))
    if rels:
        write(model / "definition" / "relationships.tmdl", "\n".join(rels))
    report = pbip / "Case.Report"
    write(report / "definition.pbir", json.dumps({"version": "4.0", "datasetReference": {"byPath": {"path": "../Case.SemanticModel"}}}))
    write(pbip / "Case.pbip", json.dumps({"version": "1.0", "artifacts": [{"report": {"path": "Case.Report"}}]}))
    write(report / "definition" / "version.json", json.dumps({"version": "2.0.0"}))
    write(report / "definition" / "report.json", json.dumps({"themeCollection": {}}))
    write(report / "definition" / "pages" / "pages.json", json.dumps({"pageOrder": ["p1"], "activePageName": "p1"}))
    write(report / "definition" / "pages" / "p1" / "page.json",
          json.dumps({"name": "p1", "displayName": "Page 1", "displayOption": "FitToPage", "width": 1280, "height": 720}))
    write(report / "definition" / "pages" / "p1" / "visuals" / visual_name(case) / "visual.json",
          json.dumps(visual_json(case, measures, host), indent=2))


def injected_item(case: dict) -> str:
    """The parser's id of the object that carries the case's injected text."""
    if case.get("injected_in") == "visual_title":
        return f"visual:{visual_name(case)}"
    if case.get("injected_in") == "column_description":
        return "column:" + next(iter(case["measure"]["column_descriptions"]))
    return f"measure:{host_table(case)}[{case['measure']['name']}]"


def case_migration(case: dict, root: Path) -> Path:
    """Create root/<case id>/ (a migration folder) and return it."""
    from pbimig.migration_folder import create_migration

    src = root / f"{case['id']}_src"
    write_pbip(case, src / "pbip")
    config = {"config_version": 1, "report_name": case["id"], "app_name": "EVAL_APP", "scope": {"pages": "all"},
              "critical_kpis": [], "source_mapping": {}, "golden": []}
    write(src / "migration_config.yaml", yaml.safe_dump(config, sort_keys=True))
    write(src / "policy.yaml", yaml.safe_dump(POLICY, sort_keys=True))
    return create_migration(case["id"].lower().replace("_", "-")[:60], src / "pbip", src / "migration_config.yaml",
                            src / "policy.yaml", root)
