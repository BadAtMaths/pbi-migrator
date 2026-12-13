"""input/migration_config.yaml: what to migrate (the policy says what is ALLOWED, this file says what is WANTED).

The format is documented in runtime/migration_config.example.yaml.
Ids (critical KPIs, golden visuals) can only be checked against the report after parsing; here we check their form.
"""

import re

from pbimig.yaml_rules import is_sf_name, secret_keys, unknown_keys

TOP_KEYS = {"config_version", "report_name", "app_name", "scope", "critical_kpis", "source_mapping", "golden"}
GOLDEN_KEYS = {"file", "visual", "selections", "role"}  # role: the RLS role the export was taken as
ITEM_ID = re.compile(r"^(measure|visual):.+")
GOLDEN_FILE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.csv$")  # a plain file name inside input/golden/


def validate_config(config: dict) -> list[str]:
    problems = unknown_keys(config, TOP_KEYS, "config")
    problems += [f"config: '{k}' looks like a credential; remove it" for k in secret_keys(config)]
    if config.get("config_version") != 1:
        problems.append("config: config_version must be 1")
    if not isinstance(config.get("report_name"), str) or not config.get("report_name"):
        problems.append("config: report_name is required")
    if not is_sf_name(config.get("app_name"), 1):
        problems.append("config: app_name is required (a plain Snowflake name, e.g. SALES_OVERVIEW_APP)")
    problems += check_scope(config.get("scope"))
    kpis = config.get("critical_kpis", [])
    if not isinstance(kpis, list) or not all(isinstance(k, str) and ITEM_ID.match(k) for k in kpis):
        problems.append("config: critical_kpis must be a list of ids like 'measure:sales[Total Sales]'")
    mapping = config.get("source_mapping", {})
    if not isinstance(mapping, dict) or not all(
            str(k).startswith("table:") and is_sf_name(v, 3) for k, v in mapping.items()):
        problems.append("config: source_mapping must map 'table:<name>' to DATABASE.SCHEMA.TABLE")
    problems += check_golden(config.get("golden", []))
    return problems


def check_scope(scope) -> list[str]:
    if not isinstance(scope, dict) or set(scope) != {"pages"}:
        return ["config: scope must be {pages: all} or {pages: [page names]}"]
    pages = scope["pages"]
    if pages == "all" or (isinstance(pages, list) and pages and all(isinstance(p, str) for p in pages)):
        return []
    return ["config: scope.pages must be 'all' or a non-empty list of page names"]


def check_golden(golden) -> list[str]:
    if not isinstance(golden, list):
        return ["config: golden must be a list"]
    problems, files = [], set()
    for i, entry in enumerate(golden):
        where = f"config.golden[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        problems += unknown_keys(entry, GOLDEN_KEYS, where)
        if not isinstance(entry.get("file"), str) or not GOLDEN_FILE.match(entry["file"]):
            problems.append(f"{where}: file must be a .csv file name in input/golden/ (no folders)")
        elif entry["file"] in files:
            problems.append(f"{where}: file {entry['file']} is listed twice")
        else:
            files.add(entry["file"])
        if not isinstance(entry.get("visual"), str) or not entry["visual"].startswith("visual:"):
            problems.append(f"{where}: visual must be a visual id like 'visual:bar01'")
        selections = entry.get("selections", {})
        if not isinstance(selections, dict) or not all(isinstance(v, list) for v in selections.values()):
            problems.append(f"{where}: selections must map a slicer parameter to a list of values")
        if "role" in entry and not (isinstance(entry["role"], str) and is_sf_name(entry["role"], 1)):
            problems.append(f"{where}: role must be a plain Snowflake role name")
    return problems
