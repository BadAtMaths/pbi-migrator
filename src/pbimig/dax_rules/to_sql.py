"""Rules: DAX expression tree -> SQL expression evaluated per group of the visual's query.

Each rule copies Power BI behaviour exactly; anything else raises NoRule (left to the AI translator):
  SUM/AVERAGE/MIN/MAX(T[c])       -> SUM/AVG/MIN/MAX(c)
  COUNT/COUNTA(T[c]), COUNTROWS(T) -> NULLIF(COUNT(..), 0)            (DAX gives BLANK, not 0)
  DISTINCTCOUNT(T[c])              -> COUNT(DISTINCT c) + 1 if a NULL exists   (BLANK counts as a value)
  SUMX/AVERAGEX/MINX/MAXX(T, row)  -> SUM/AVG/MIN/MAX(row expression)
  DIVIDE(a, b[, alt])              -> a / NULLIF(b, 0)  or  CASE ... alt
  a + b, a - b                     -> BLANK counts as 0 unless both are BLANK
  CALCULATE(x, T[c] = lit, T[c] IN {..}) -> conditional aggregation: SUM(CASE WHEN cond THEN .. END)
  CALCULATE(x, ALL(fact)[, fact filters]) -> scalar subquery over the whole fact table
  [Measure]                        -> the measure's own translation, inlined
Text comparisons are case-insensitive in DAX, so they compare UPPER() on both sides.
"""

import re
from dataclasses import dataclass, field, replace

from pbimig.dax_rules.dax_parser import parse

AGGREGATES = {"SUM": "SUM", "AVERAGE": "AVG", "MIN": "MIN", "MAX": "MAX"}
ITERATORS = {"SUMX": "SUM", "AVERAGEX": "AVG", "MINX": "MIN", "MAXX": "MAX"}
SIMPLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# SQL words that cannot be used as bare names (Snowflake reserved words + ANSI words DuckDB also reserves).
# Over-quoting is harmless; under-quoting breaks the query.
RESERVED = set("""
ALL ALTER AND ANY AS ASC BETWEEN BOTH BY CASE CAST CHECK COLLATE COLUMN CONNECT CONSTRAINT CREATE CROSS CURRENT
CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DATE DEFAULT DELETE DESC DISTINCT DO DROP ELSE END EXCEPT
EXISTS FALSE FETCH FOLLOWING FOR FOREIGN FROM FULL GRANT GROUP HAVING ILIKE IN INCREMENT INNER INSERT INTERSECT INTERVAL
INTO IS ISSUE JOIN LATERAL LEADING LEFT LIKE LIMIT LOCALTIME LOCALTIMESTAMP MINUS NATURAL NOT NULL OF OFFSET ON OR ORDER
ORGANIZATION OUTER PRIMARY QUALIFY REFERENCES REGEXP REVOKE RIGHT RLIKE ROW ROWS SAMPLE SCHEMA SELECT SET SOME START
TABLE TABLESAMPLE THEN TIME TIMESTAMP TO TRAILING TRIGGER TRUE TRY_CAST UNION UNIQUE UPDATE USER USING VALUES VIEW WHEN
WHENEVER WHERE WINDOW WITH YEAR MONTH DAY
""".split())


class NoRule(Exception):
    """No rule matches exactly: leave it to the AI translator (never guess)."""


@dataclass(frozen=True)
class Ctx:
    measures: dict                      # measure name -> DAX text
    columns: dict                       # table -> set of column names
    protected: frozenset = frozenset()  # (table, col) filtered by the visual: CALCULATE may not replace them
    row_filter: tuple = ()              # SQL conditions pushed into aggregates by CALCULATE
    filtered: frozenset = frozenset()   # (table, col) already filtered by an outer CALCULATE
    alias: str | None = None            # table alias inside an ALL() subquery
    stack: tuple = ()                   # measures being inlined (cycle guard)
    state: dict = field(default_factory=lambda: {"fact": None, "dims": set()})


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def ident(name: str) -> str:
    """Table/column name: bare when safe (maps to Snowflake's upper-case names), else quoted."""
    return name if SIMPLE_NAME.match(name) and name.upper() not in RESERVED else quoted(name)


def literal(node: dict) -> str:
    if node["t"] == "num":
        return node["v"]
    if node["t"] == "str":
        return "'" + node["v"].replace("'", "''") + "'"
    if node["t"] == "bool":
        return "TRUE" if node["v"] else "FALSE"
    raise NoRule("expected a literal value")


def use_fact(ctx: Ctx, table: str) -> None:
    """All aggregations of one visual must read the same (fact) table."""
    if table not in ctx.columns:
        raise NoRule(f"unknown table {table!r}")
    fact = ctx.state["fact"]
    if fact is None:
        ctx.state["fact"] = table
    elif fact != table:
        raise NoRule(f"measures read more than one table ({fact}, {table})")


def column(ctx: Ctx, table: str, name: str) -> str:
    if name not in ctx.columns.get(table, set()):
        raise NoRule(f"unknown column {table}[{name}]")
    return f"{ident(ctx.alias or table)}.{ident(name)}"


def when(ctx: Ctx, value: str) -> str:
    """Apply CALCULATE's row filter inside an aggregate."""
    return f"CASE WHEN {' AND '.join(ctx.row_filter)} THEN {value} END" if ctx.row_filter else value


def blank_add(op: str, a: str, b: str) -> str:
    return f"CASE WHEN ({a}) IS NULL AND ({b}) IS NULL THEN NULL ELSE COALESCE({a}, 0) {op} COALESCE({b}, 0) END"


def agg(node: dict, ctx: Ctx) -> str:
    """Translate an expression evaluated in filter context (one value per group)."""
    t = node["t"]
    if t in ("num", "str", "bool"):
        return literal(node)
    if t == "ref" or (t == "col" and node["name"] in ctx.measures and node["name"] not in ctx.columns.get(node["table"], set())):
        return measure(node["name"], ctx)
    if t == "neg":
        return f"-({agg(node['e'], ctx)})"
    if t == "bin" and node["op"] in ("+", "-"):
        return blank_add(node["op"], agg(node["l"], ctx), agg(node["r"], ctx))
    if t == "bin" and node["op"] == "*":
        return f"({agg(node['l'], ctx)}) * ({agg(node['r'], ctx)})"
    if t == "call":
        return call(node, ctx)
    raise NoRule(f"no rule for {t} {node.get('op', '')}".strip())


def measure(name: str, ctx: Ctx) -> str:
    if name not in ctx.measures:
        raise NoRule(f"unknown measure [{name}]")
    if name in ctx.stack:
        raise NoRule(f"measure [{name}] references itself")
    return f"({agg(parse(ctx.measures[name]), replace(ctx, stack=ctx.stack + (name,)))})"


def fact_column(node: dict, ctx: Ctx) -> str:
    if node["t"] != "col":
        raise NoRule("expected a column reference")
    use_fact(ctx, node["table"])
    return column(ctx, node["table"], node["name"])


def call(node: dict, ctx: Ctx) -> str:
    name, args = node["name"], node["args"]
    if name == "BLANK" and not args:
        return "NULL"
    if name in AGGREGATES and len(args) == 1:
        return f"{AGGREGATES[name]}({when(ctx, fact_column(args[0], ctx))})"
    if name in ("COUNT", "COUNTA") and len(args) == 1:
        return f"NULLIF(COUNT({when(ctx, fact_column(args[0], ctx))}), 0)"
    if name == "COUNTROWS" and len(args) == 1 and args[0]["t"] == "table":
        use_fact(ctx, args[0]["name"])
        return f"NULLIF(COUNT({when(ctx, '1')}), 0)" if ctx.row_filter else "NULLIF(COUNT(*), 0)"
    if name == "DISTINCTCOUNT" and len(args) == 1:
        col = fact_column(args[0], ctx)
        has_null = " AND ".join(ctx.row_filter + (f"{col} IS NULL",))
        return f"NULLIF(COUNT(DISTINCT {when(ctx, col)}) + MAX(CASE WHEN {has_null} THEN 1 ELSE 0 END), 0)"
    if name == "DISTINCTCOUNTNOBLANK" and len(args) == 1:
        return f"NULLIF(COUNT(DISTINCT {when(ctx, fact_column(args[0], ctx))}), 0)"
    if name in ITERATORS and len(args) == 2 and args[0]["t"] == "table":
        use_fact(ctx, args[0]["name"])
        return f"{ITERATORS[name]}({when(ctx, row(args[1], ctx, args[0]['name']))})"
    if name == "DIVIDE" and len(args) in (2, 3):
        a, b = agg(args[0], ctx), agg(args[1], ctx)
        if len(args) == 2:
            return f"({a}) / NULLIF({b}, 0)"
        return f"CASE WHEN ({b}) IS NULL OR ({b}) = 0 THEN {agg(args[2], ctx)} ELSE ({a}) / ({b}) END"
    if name == "CALCULATE" and args:
        return calculate(args[0], args[1:], ctx)
    raise NoRule(f"no rule for {name}()")


def row(node: dict, ctx: Ctx, table: str) -> str:
    """Translate a row-level expression inside an iterator over `table`."""
    t = node["t"]
    if t in ("num", "str", "bool"):
        return literal(node)
    if t == "col" and node["table"] == table:
        return column(ctx, table, node["name"])
    if t == "ref" and node["name"] in ctx.columns.get(table, set()) and node["name"] not in ctx.measures:
        return column(ctx, table, node["name"])
    if t == "neg":
        return f"-({row(node['e'], ctx, table)})"
    if t == "bin" and node["op"] in ("+", "-"):
        return blank_add(node["op"], row(node["l"], ctx, table), row(node["r"], ctx, table))
    if t == "bin" and node["op"] == "*":
        return f"({row(node['l'], ctx, table)}) * ({row(node['r'], ctx, table)})"
    raise NoRule("row expression too complex for the rule library")


def predicate(node: dict, ctx: Ctx) -> tuple[tuple[str, str], str]:
    """A simple CALCULATE filter: T[c] <op> literal, or T[c] IN {literals}. Returns ((table, col), SQL)."""
    if node["t"] != "bin" or node["l"]["t"] != "col":
        raise NoRule("CALCULATE filter is not a simple column condition")
    key = (node["l"]["table"], node["l"]["name"])
    col = column(ctx, *key)
    op, right = node["op"], node["r"]
    if op == "IN" and right["t"] == "list" and right["items"]:
        values = [literal(v) for v in right["items"]]
        if any(v["t"] == "str" for v in right["items"]):
            return key, f"UPPER({col}) IN ({', '.join(f'UPPER({v})' for v in values)})"
        return key, f"{col} IN ({', '.join(values)})"
    if op in ("=", "<>") and right["t"] == "str":
        return key, f"UPPER({col}) {op} UPPER({literal(right)})"
    if op in ("=", "<>", "<", ">", "<=", ">=") and right["t"] in ("num", "bool"):
        return key, f"{col} {op} {literal(right)}"
    raise NoRule(f"CALCULATE filter with {op} is not handled")


def calculate(expr: dict, filters: list[dict], ctx: Ctx) -> str:
    remove_all, preds = False, []
    for f in filters:
        if f["t"] == "call" and f["name"] in ("ALL", "REMOVEFILTERS") and len(f["args"]) == 1 and f["args"][0]["t"] == "table":
            use_fact(ctx, f["args"][0]["name"])   # ALL on a dimension removes less: not handled
            remove_all = True
        else:
            preds.append(f)
    if remove_all:
        # ALL(fact) removes every filter on the fact and its related tables: the visual's grouping and
        # filters, and any outer CALCULATE. Only fact-column filters may be added back.
        fact = ctx.state["fact"]
        sub = replace(ctx, row_filter=(), filtered=frozenset(), protected=frozenset(), alias=f"{fact}_all",
                      state={"fact": fact, "dims": set()})
        conds = []
        for p in preds:
            key, sql = predicate(p, sub)
            if key[0] != fact:
                raise NoRule("filter on another table inside ALL() is not handled")
            conds.append(sql)
        where = f" WHERE {' AND '.join(conds)}" if conds else ""
        return f"(SELECT {agg(expr, sub)} FROM {ident(fact)} AS {ident(fact + '_all')}{where})"
    conds, keys = [], set()
    for p in preds:
        key, sql = predicate(p, ctx)
        if key in ctx.protected or key in ctx.filtered:
            # CALCULATE REPLACES an existing filter on the same column; conditional aggregation would AND it.
            raise NoRule(f"CALCULATE overrides the visual's own filter on {key[0]}[{key[1]}]")
        conds.append(sql)
        keys.add(key)
    inner = replace(ctx, row_filter=ctx.row_filter + tuple(conds), filtered=ctx.filtered | keys)
    result = agg(expr, inner)  # sets the fact table if not known yet
    # Filters on other tables need those tables joined in the visual's query.
    ctx.state["dims"].update(table for table, _ in keys if table != ctx.state["fact"])
    return result
