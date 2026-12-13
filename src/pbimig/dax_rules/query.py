"""Build ONE SQL query per visual, at the visual's grain (runtime/CLAUDE.md "one parameterized query per visual").

Request (built from parsed/*.json by the pipeline, or from a dataset case by the evals):
    {"measures":      {"Total Sales": "SUM(sales[amount])", ...},    # every measure of the model
     "columns":       {"sales": ["amount", ...], ...},               # table -> columns
     "relationships": [{"from_table", "from_column", "to_table", "to_column", "is_active", ...}],
     "visual":        {"group_by": [["store", "region"]], "values": ["Total Sales"],
                       "filters": [{"table", "column", "values": [...]}]}}
Shape of the SQL:
    SELECT <group columns>, <measures> FROM fact LEFT JOIN dims ... WHERE <visual filters> GROUP BY ...
LEFT JOIN keeps fact rows with no matching dimension row (Power BI shows them as "(Blank)").
Rows where every measure is BLANK are removed, as Power BI hides them.
Names are model names; mapping them to Snowflake object names is a later step (check-fields).
"""

import re

from pbimig.dax_rules.dax_parser import parse
from pbimig.dax_rules.to_sql import Ctx, NoRule, agg, ident, literal, quoted


def output_name(measure: str) -> str:
    """'Margin %' -> margin_pct, 'Total Sales' -> total_sales."""
    name = re.sub(r"[^0-9a-zA-Z]+", "_", measure.replace("%", " pct ")).strip("_").lower()
    return name if name and not name[0].isdigit() else f"m_{name}"


def join_for(fact: str, dim: str, relationships: list[dict]) -> str:
    """Single-hop, active, many-to-one relationship fact -> dim, else no rule."""
    for r in relationships:
        if (r["from_table"], r["to_table"]) == (fact, dim) and r.get("is_active", True) \
                and r.get("from_cardinality", "many") == "many" and r.get("to_cardinality", "one") == "one":
            return (f"LEFT JOIN {ident(dim)} ON {ident(fact)}.{ident(r['from_column'])} = "
                    f"{ident(dim)}.{ident(r['to_column'])}")
    raise NoRule(f"no direct many-to-one relationship from {fact} to {dim}")


def visual_filter(f: dict, columns: dict) -> str:
    if f["column"] not in columns.get(f["table"], set()) or not f.get("values"):
        raise NoRule(f"visual filter on {f['table']}[{f['column']}] not handled")
    col = f"{ident(f['table'])}.{ident(f['column'])}"
    values = [{"t": "str" if isinstance(v, str) else "num", "v": v if isinstance(v, str) else str(v)} for v in f["values"]]
    if any(v["t"] == "str" for v in values):
        return f"UPPER({col}) IN ({', '.join(f'UPPER({literal(v)})' for v in values)})"
    return f"{col} IN ({', '.join(literal(v) for v in values)})"


def slicer_options_query(table: str, column: str, columns: dict) -> str:
    """The values a slicer offers: every distinct value of its column."""
    if column not in set(columns.get(table, [])):
        raise NoRule(f"unknown column {table}[{column}]")
    col = f"{ident(table)}.{ident(column)}"
    return f"SELECT DISTINCT {col} AS {quoted(column)} FROM {ident(table)} ORDER BY {quoted(column)}"


TEXT_TYPES = {"string", "varchar", "text"}


def parameter_specs(parameters: list, request: dict) -> list[dict]:
    """Slicer columns -> run-time parameters. Each becomes a {{name}} marker in the WHERE clause that
    templates/helpers.py replaces with TRUE (nothing selected) or `col IN (?, ...)` with bound values."""
    columns = {t: set(cols) for t, cols in request["columns"].items()}
    types = request.get("column_types", {})
    specs, names = [], set()
    for table, column in sorted(tuple(p) for p in parameters):
        if column not in columns.get(table, set()):
            raise NoRule(f"unknown slicer column {table}[{column}]")
        name = re.sub(r"[^a-z0-9]+", "_", f"{table}_{column}".lower()).strip("_") or "param"
        while name in names:
            name += "_"
        names.add(name)
        specs.append({"name": name, "table": table, "column": column, "sql": f"{ident(table)}.{ident(column)}",
                      "text": str(types.get(table, {}).get(column, "")).lower() in TEXT_TYPES})
    return specs


def build_query(request: dict) -> tuple[str, list[dict]]:
    """Return (SQL, parameter specs). The SQL contains one {{name}} marker per parameter."""
    visual = request["visual"]
    columns = {t: set(cols) for t, cols in request["columns"].items()}
    group = [tuple(g) for g in visual.get("group_by", [])]
    filters = visual.get("filters", [])
    # Slicer columns: filtered at run time, so CALCULATE on them would replace the user's selection.
    params = parameter_specs(visual.get("parameters", []), request)
    if not visual.get("values"):
        raise NoRule("visual has no measures")
    ctx = Ctx(measures=request["measures"], columns=columns,
              protected=frozenset(group) | {(f["table"], f["column"]) for f in filters}
              | {(p["table"], p["column"]) for p in params})

    measures_sql = []
    for name in visual["values"]:
        if name not in request["measures"]:
            raise NoRule(f"unknown measure [{name}]")
        measures_sql.append((output_name(name), agg(parse(request["measures"][name]), ctx)))
    fact = ctx.state["fact"]
    if fact is None:
        raise NoRule("measures read no table")

    for table, col in group:
        if col not in columns.get(table, set()):
            raise NoRule(f"unknown column {table}[{col}]")
    dims = sorted(({t for t, _ in group} | {f["table"] for f in filters} | {p["table"] for p in params}
                   | ctx.state["dims"]) - {fact})
    joins = [join_for(fact, dim, request.get("relationships", [])) for dim in dims]

    names = [c for _, c in group]
    group_cols = [(f"{ident(t)}.{ident(c)}", c if names.count(c) == 1 else f"{t}_{c}") for t, c in group]
    # Output names are always quoted: safe even for words like "both", and lower-case in Snowflake.
    select = [f"{sql} AS {quoted(alias)}" for sql, alias in group_cols] + [f"{sql} AS {quoted(alias)}" for alias, sql in measures_sql]
    sql = f"SELECT {', '.join(select)} FROM {ident(fact)}"
    sql += "".join(f" {j}" for j in joins)
    conditions = [visual_filter(f, columns) for f in filters] + ["{{" + p["name"] + "}}" for p in params]
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    if not group:
        return sql, params  # a card: one row, BLANK stays visible as "(Blank)"
    sql += " GROUP BY " + ", ".join(s for s, _ in group_cols)
    all_blank = " AND ".join(f"{quoted(alias)} IS NULL" for alias, _ in measures_sql)
    order = ", ".join(quoted(alias) for _, alias in group_cols)
    return f"SELECT * FROM ({sql}) AS v WHERE NOT ({all_blank}) ORDER BY {order}", params
