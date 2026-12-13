"""Find the data sources behind a Power Query (M) expression, without running it.

Used to flag non-Snowflake sources and heavy transformations, and to read the Snowflake
database/schema/table a table is loaded from.
"""

import re

CONNECTORS = [
    ("snowflake", r"\bSnowflake\.Databases\s*\("),
    ("sqlserver", r"\bSql\.Databases?\s*\("),
    ("oracle", r"\bOracle\.Database\s*\("),
    ("postgresql", r"\bPostgreSQL\.Database\s*\("),
    ("databricks", r"\bDatabricks\.\w+\s*\("),
    ("odbc", r"\bOdbc\.\w+\s*\("),
    ("excel", r"\bExcel\.Workbook\s*\("),
    ("csv", r"\bCsv\.Document\s*\("),
    ("file", r"\b(File|Folder)\.(Contents|Files)\s*\("),
    ("sharepoint", r"\bSharePoint\.\w+\s*\("),
    ("web", r"\bWeb\.Contents\s*\("),
    ("dataverse", r"\b(CommonDataService|Dataverse)\.\w+\s*\("),
    ("analysis_services", r"\bAnalysisServices\.\w+\s*\("),
    ("dataflow", r"\b(PowerPlatform|PowerBI)\.Dataflows\s*\("),
    ("fabric", r"\b(Lakehouse|Fabric)\.\w+\s*\("),
]
# "Enter data" tables: the expression itself contains data rows.
INLINE_DATA = re.compile(r"#table\s*\(|Table\.FromRows\s*\(|Binary\.FromText\s*\(")
NAVIGATION = re.compile(r'\[Name\s*=\s*"([^"]+)"\s*,\s*Kind\s*=\s*"(Database|Schema|Table|View)"\]')
STEP = re.compile(r'^\s*(#"[^"]+"|[A-Za-z_]\w*)\s*=', re.MULTILINE)
TABLE_FUNCTION = re.compile(r"\bTable\.(\w+)\s*\(")


def analyze_m(expression: str) -> dict:
    expression = expression or ""
    found = sorted(name for name, pattern in CONNECTORS if re.search(pattern, expression))
    nav = {kind.lower(): name for name, kind in NAVIGATION.findall(expression)}
    snowflake_object = None
    if "snowflake" in found and nav:
        snowflake_object = {"database": nav.get("database"), "schema": nav.get("schema"),
                            "table": nav.get("table") or nav.get("view")}
    return {
        "connectors": found,
        "inline_data": bool(INLINE_DATA.search(expression)),
        "native_query": "Value.NativeQuery" in expression or "Query=" in expression.replace(" ", ""),
        "snowflake_object": snowflake_object,
        "step_count": len(STEP.findall(expression)),
        "table_functions": sorted(set(TABLE_FUNCTION.findall(expression))),
    }
