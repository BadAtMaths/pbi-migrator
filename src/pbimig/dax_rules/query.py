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
from pbimig.dax_rules.to_sql import Ctx, NeedsTimeIntel, NoRule, agg, ident, literal, piece_cte, quoted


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
    try:
        measures_sql = translate_measures(visual["values"], request, ctx)
    except NeedsTimeIntel:
        return build_time_query(request)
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


def translate_measures(names: list, request: dict, ctx: Ctx) -> list[tuple[str, str]]:
    out = []
    for name in names:
        if name not in request["measures"]:
            raise NoRule(f"unknown measure [{name}]")
        out.append((output_name(name), agg(parse(request["measures"][name]), ctx)))
    return out


# ---- time mode: TOTALYTD / DATESYTD / SAMEPERIODLASTYEAR ---------------------------------------------
# Shape (k0.. = the visual's date-table columns, D = date table, d = its date column):
#   ctx_dates  each row of the visual with every date in it          SELECT DISTINCT D.month_start AS k0, D.d AS ctx_date
#   map_ytd    dates from 1 January to the last date in context      (per k0)
#   map_sply   the same dates one year earlier                      (per k0)
#   agg_base   ordinary aggregates: fact LEFT JOIN D, GROUP BY k0   (keeps facts with no date: the "(Blank)" row)
#   agg_<map>  aggregates over the facts on the map's dates
#   SELECT k0, <measures combining agg_*.p0..> FROM (all k0) LEFT JOIN agg_* ...
# DAX semantics copied: a time function on the date column of a relationship replaces every filter on the
# date table (visual grouping, filters, slicers on it); filters on other tables still apply.
# SAMEPERIODLASTYEAR shifts each date back one year; when a date is the last day of its month, the rest of
# the shifted month is included too (Feb 28 2025 -> Feb 28 AND 29 2024), as DAX's DATEADD does.
# Plain joins only (no correlated subqueries), so it runs the same on Snowflake and DuckDB.

def shifted(sql: str) -> str:
    return f"CAST({sql} - INTERVAL '1 year' AS DATE)"


def map_sql(kind: str, source: str, keys: list[str], table: str, col: str) -> str:
    """The dates of one date map, built from the dates of `source` (same columns: keys + ctx_date)."""
    d, k = f"d.{ident(col)}", "".join(f"s.{key}, " for key in keys)
    if kind == "ytd":
        group = f" GROUP BY {', '.join(keys)}" if keys else ""
        last = f"(SELECT {''.join(key + ', ' for key in keys)}MAX(ctx_date) AS mx FROM {source}{group})"
        return (f"SELECT {k}{d} AS ctx_date FROM {last} AS s JOIN {ident(table)} AS d "
                f"ON {d} BETWEEN CAST(DATE_TRUNC('year', s.mx) AS DATE) AND s.mx")
    back = shifted("s.ctx_date")
    return (f"SELECT {k}{d} AS ctx_date FROM {source} AS s JOIN {ident(table)} AS d ON {d} = {back} UNION "
            f"SELECT {k}{d} AS ctx_date FROM {source} AS s JOIN {ident(table)} AS d "
            f"ON {d} > {back} AND {d} <= LAST_DAY({back}) WHERE s.ctx_date = LAST_DAY(s.ctx_date)")


def date_key(fact: str, table: str, col: str, relationships: list[dict]) -> str:
    """The fact column related to the date column (active, many-to-one), else no rule."""
    for r in relationships:
        if (r["from_table"], r["to_table"], r["to_column"]) == (fact, table, col) and r.get("is_active", True) \
                and r.get("from_cardinality", "many") == "many" and r.get("to_cardinality", "one") == "one":
            return r["from_column"]
    raise NoRule(f"time intelligence needs an active relationship {fact} -> {table}[{col}]")


def build_time_query(request: dict) -> tuple[str, list[dict]]:
    visual = request["visual"]
    columns = {t: set(cols) for t, cols in request["columns"].items()}
    group = [tuple(g) for g in visual.get("group_by", [])]
    filters = visual.get("filters", [])
    params = parameter_specs(visual.get("parameters", []), request)
    ctx = Ctx(measures=request["measures"], columns=columns,
              protected=frozenset(group) | {(f["table"], f["column"]) for f in filters}
              | {(p["table"], p["column"]) for p in params},
              state={"fact": None, "dims": set(), "pieces": {}, "date": None})
    try:
        measures_sql = translate_measures(visual["values"], request, ctx)
    except NeedsTimeIntel:
        raise NoRule("time intelligence inside ALL() is not handled") from None
    fact, (table, col) = ctx.state["fact"], ctx.state["date"]
    if fact is None:
        raise NoRule("measures read no table")
    date_type = str(request.get("column_types", {}).get(table, {}).get(col, "date")).lower()
    if date_type not in ("date", "datetime"):
        raise NoRule(f"time intelligence on {table}[{col}], which is not a date column")
    fk = date_key(fact, table, col, request.get("relationships", []))
    for t, c in group:
        if t != table or c not in columns.get(t, set()):
            raise NoRule("time intelligence in a visual grouped by a column outside the date table is not handled")

    keys = [f"k{i}" for i in range(len(group))]
    on_date = [visual_filter(f, columns) for f in filters if f["table"] == table] + \
              ["{{" + p["name"] + "}}" for p in params if p["table"] == table]
    on_other = [visual_filter(f, columns) for f in filters if f["table"] != table] + \
               ["{{" + p["name"] + "}}" for p in params if p["table"] != table]
    others = sorted((ctx.state["dims"] | {f["table"] for f in filters} | {p["table"] for p in params})
                    - {fact, table})
    joins = "".join(f" {join_for(fact, dim, request.get('relationships', []))}" for dim in others)

    def where(conds: list[str]) -> str:
        return f" WHERE {' AND '.join(conds)}" if conds else ""

    def by(cols: list[str]) -> str:
        return f" GROUP BY {', '.join(cols)}" if cols else ""

    d = ident(table)
    group_sql = [f"{d}.{ident(c)}" for _, c in group]
    pieces = ctx.state["pieces"]
    ctes = [f"ctx_dates AS (SELECT DISTINCT {''.join(f'{g} AS {k}, ' for g, k in zip(group_sql, keys))}"
            f"{d}.{ident(col)} AS ctx_date FROM {d}{where(on_date)})"]
    maps = sorted({path[:i] for path in pieces for i in range(1, len(path) + 1)}, key=lambda p: (len(p), p))
    for path in maps:
        source = "ctx_dates" if len(path) == 1 else "map_" + "_".join(path[:-1])
        ctes.append(f"map_{'_'.join(path)} AS ({map_sql(path[-1], source, keys, table, col)})")
    for path in sorted(pieces, key=lambda p: (len(p), p)):
        aggs = ", ".join(f"{sql} AS p{i}" for i, sql in enumerate(pieces[path]))
        if not path:   # ordinary measures: the fact table drives, like build_query
            select = "".join(f"{g} AS {k}, " for g, k in zip(group_sql, keys))
            ctes.append(f"agg_base AS (SELECT {select}{aggs} FROM {ident(fact)} LEFT JOIN {d} ON "
                        f"{ident(fact)}.{ident(fk)} = {d}.{ident(col)}{joins}{where(on_date + on_other)}{by(group_sql)})")
        else:
            m = "map_" + "_".join(path)
            ctes.append(f"{piece_cte(path)} AS (SELECT {''.join(f'{m}.{k}, ' for k in keys)}{aggs} FROM {m} "
                        f"JOIN {ident(fact)} ON {ident(fact)}.{ident(fk)} = {m}.ctx_date{joins}{where(on_other)}"
                        f"{by([f'{m}.{k}' for k in keys])})")

    if keys:
        rows = f"SELECT DISTINCT {', '.join(keys)} FROM ctx_dates" + (f" UNION SELECT {', '.join(keys)} FROM agg_base" if () in pieces else "")
    else:
        rows = "SELECT 1 AS one"
    names = [c for _, c in group]
    aliases = [c if names.count(c) == 1 else f"{t}_{c}" for t, c in group]
    body = "SELECT " + ", ".join([f"r.{k} AS {quoted(a)}" for k, a in zip(keys, aliases)]
                                 + [f"{m} AS {quoted(a)}" for a, m in measures_sql])
    body += f" FROM ({rows}) AS r"
    for path in sorted(pieces, key=lambda p: (len(p), p)):
        cte = piece_cte(path)
        on = " AND ".join(f"{cte}.{k} IS NOT DISTINCT FROM r.{k}" for k in keys) or "TRUE"
        body += f" LEFT JOIN {cte} ON {on}"
    # The WITH stays first, so real mode (helpers.add_sources) can merge its table definitions into it.
    with_ = f"WITH {', '.join(ctes)} "
    if not group:
        return with_ + body, params
    all_blank = " AND ".join(f"{quoted(a)} IS NULL" for a, _ in measures_sql)
    order = ", ".join(quoted(a) for a in aliases)
    return f"{with_}SELECT * FROM ({body}) AS v WHERE NOT ({all_blank}) ORDER BY {order}", params
