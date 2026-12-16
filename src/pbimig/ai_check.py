"""ai_check: may this AI-written SQL enter the app? Two checks, both plain code.

1. read_sql: reads the query word by word. Everything must be on a list: SQL keywords, functions that work the same in
   Snowflake and DuckDB, the request's tables and columns, and names the query itself defines with AS. So an unknown
   function, file, table or second statement is refused because nobody allowed it, not because someone thought of it.
2. try_sql: runs it on made-up data (DuckDB, no access to files): right columns, one row per grain, slicers and filters
   really filter, and measures the rules CAN translate give the rules' numbers.
Passing means "well-formed and plausible", never "correct": only reconcile compares with Power BI.
"""

import re
import threading

from pbimig.dax_rules import translate_visual
from pbimig.dax_rules.to_sql import ident, quoted
from pbimig.dax_rules.query import output_name

MAX_LENGTH = 20_000
TIMEOUT_S = 30
TOKEN = re.compile(r"""\s+ | (?P<comment>--|/\*) | (?P<string>'(?:[^']|'')*') | (?P<quoted>"(?:[^"]|"")+")
                     | (?P<marker>\{\{[a-z0-9_]+\}\}) | (?P<number>\d+(?:\.\d+)?) | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
                     | (?P<op>::|\|\||<>|<=|>=|!=|[(),.+\-*/%=<>])""", re.VERBOSE)
KEYWORDS = set("""
SELECT FROM WHERE GROUP BY ORDER HAVING QUALIFY WITH AS ON JOIN LEFT RIGHT FULL INNER OUTER CROSS UNION ALL EXCEPT
INTERSECT AND OR NOT IN IS NULL BETWEEN LIKE EXISTS CASE WHEN THEN ELSE END DISTINCT TRUE FALSE ASC DESC NULLS FIRST LAST
OVER PARTITION ROWS RANGE UNBOUNDED PRECEDING FOLLOWING CURRENT ROW WITHIN LIMIT INTERVAL CURRENT_DATE
DATE TIMESTAMP INTEGER BIGINT DOUBLE FLOAT DECIMAL NUMERIC VARCHAR BOOLEAN
""".split())
BEFORE_PAREN = KEYWORDS - {"NULL", "TRUE", "FALSE", "END", "CURRENT_DATE", "ROW", "LIMIT", "INTERVAL", "ASC", "DESC"}
# Same name, same meaning in Snowflake and DuckDB. Left out on purpose: GREATEST/LEAST/CONCAT (treat blanks
# differently), DATEDIFF/DATEADD (other arguments), anything that reads files, settings or the network.
FUNCTIONS = set("""
SUM AVG MIN MAX COUNT MEDIAN STDDEV_SAMP STDDEV_POP VAR_SAMP VAR_POP PERCENTILE_CONT PERCENTILE_DISC MAX_BY MIN_BY LISTAGG
ABS ROUND FLOOR CEIL SQRT POWER EXP LN MOD SIGN COALESCE NULLIF CAST
UPPER LOWER TRIM LTRIM RTRIM LENGTH SUBSTR REPLACE LEFT RIGHT CONTAINS
DATE_TRUNC LAST_DAY YEAR QUARTER MONTH DAY
RANK DENSE_RANK ROW_NUMBER NTILE PERCENT_RANK CUME_DIST LAG LEAD FIRST_VALUE LAST_VALUE
""".split())
END_OF_FROM = {"WHERE", "GROUP", "ORDER", "HAVING", "QUALIFY", "LIMIT", "UNION", "EXCEPT", "INTERSECT", "SELECT"}


def tokens(sql: str) -> tuple[list[tuple[str, str]], str | None]:
    """[(kind, text)], problem. Anything the pattern does not know (; $ @ [ ? \\ ...) stops the reading."""
    out, at = [], 0
    while at < len(sql):
        match = TOKEN.match(sql, at)
        if not match:
            return out, f"{sql[at]!r} is not allowed in a query (one SELECT, no ; and no special characters)"
        kind = match.lastgroup
        if kind == "comment":
            return out, "comments are not allowed"
        if kind == "string" and "\\" in match.group():
            return out, "a backslash in text is not allowed (Snowflake reads it differently)"
        if kind:
            out.append((kind, match.group()))
        at = match.end()
    return out, None


def key(kind: str, text: str) -> str:
    """How Snowflake reads a name: bare = upper case, quoted = exactly as written."""
    return text[1:-1].replace('""', '"') if kind == "quoted" else text.upper()


def name_key(name: str) -> str:
    written = ident(name)
    return key("quoted" if written.startswith('"') else "word", written)


def read_sql(sql: str, request: dict) -> list[str]:
    """Problems found by reading the query; [] = every word is allowed."""
    if not isinstance(sql, str) or not sql.strip():
        return ["no SQL given"]
    if len(sql) > MAX_LENGTH:
        return [f"the query is longer than {MAX_LENGTH} characters"]
    toks, problem = tokens(sql)
    if problem:
        return [problem]
    if not toks or toks[0][1].upper() not in ("SELECT", "WITH"):
        return [f"the query must start with SELECT or WITH, not {toks[0][1]}"]

    tables = {name_key(t): t for t in request["tables"]}
    columns_of = {name_key(t): {name_key(c) for c in spec["columns"]} for t, spec in request["tables"].items()}
    columns = set().union(*columns_of.values())
    bare_only = {c for c in columns | set(tables) if c == c.upper()}  # written without quotes
    def at(i):
        return toks[i] if 0 <= i < len(toks) else ("end", "")
    def is_name(i):
        return at(i)[0] in ("word", "quoted")
    def word(i):
        return at(i)[1].upper() if at(i)[0] == "word" else at(i)[1]

    steps = {key(*at(i)) for i in range(len(toks)) if is_name(i) and word(i + 1) == "AS" and word(i + 2) == "("
             and word(i - 1) in ("WITH", ",")}
    aliases = {key(*at(i + 1)) for i in range(len(toks)) if word(i) == "AS" and is_name(i + 1)}
    problems = [f"WITH step {s} has the name of a model table: choose another name" for s in sorted(steps & set(tables))]
    known = set(tables) | columns | aliases | steps

    depth_in_from = [False]  # per open parenthesis: are we in its FROM part? (a comma there is a comma join)
    for i, (kind, text) in enumerate(toks):
        w = word(i)
        if text == "(":
            depth_in_from.append(False)
        elif text == ")":
            if len(depth_in_from) == 1:
                return problems + ["a ) without its ("]
            depth_in_from.pop()
        elif text == "," and depth_in_from[-1]:
            problems.append("comma between tables: use JOIN ... ON")
        elif kind == "word" and w in END_OF_FROM:
            depth_in_from[-1] = False

        compares = w == "FROM" and word(i - 1) == "DISTINCT" and word(i - 2) in ("IS", "NOT")  # IS DISTINCT FROM
        if kind == "word" and w in ("FROM", "JOIN") and not compares:
            depth_in_from[-1] = True
            target = at(i + 1)
            if target[1] != "(" and (not is_name(i + 1) or key(*target) not in set(tables) | steps or word(i + 2) in (".", "(")):
                problems.append(f"{w} {target[1]}{at(i + 2)[1] if word(i + 2) in ('.', '(') else ''}: "
                                "only the request's tables and WITH steps can be read")
        if kind == "word" and w == "DESC" and word(i + 1) != "NULLS":
            problems.append("DESC needs NULLS FIRST or NULLS LAST (Snowflake and DuckDB sort blanks differently)")

        if not is_name(i) or (word(i - 1) == "AS" and word(i + 1) != "("):
            continue
        if word(i + 1) == "(":
            if key(kind, text) in steps or (kind == "word" and w in BEFORE_PAREN | FUNCTIONS):
                continue
            problems.append(f"function {text} is not on the allowed list")
        owner = key(*at(i - 2)) if word(i - 1) == "." and is_name(i - 2) else None
        if word(i + 1) == "(":
            pass
        elif owner in columns_of and owner not in aliases and key(kind, text) not in columns_of[owner]:
            hint = ", write it without quotes" if key(kind, text).upper() in columns_of[owner] else ""
            problems.append(f"{at(i - 2)[1]} has no column {text} in the request{hint}")
        elif kind == "quoted" and key(kind, text) not in known and key(kind, text).upper() in bare_only:
            problems.append(f"write {text} without quotes, as in the request")
        elif not (kind == "word" and w in KEYWORDS) and key(kind, text) not in known:
            problems.append(f"unknown name {text}: use only names from the request, or define it with AS")
    if len(depth_in_from) != 1:
        problems.append("a ( without its )")

    found_markers = {t for k, t in toks if k == "marker"}
    wanted = {s["marker"] for s in request["slicers"]}
    problems += [f"slicer marker {m} is missing: put it in the WHERE of every part it filters" for m in sorted(wanted - found_markers)]
    problems += [f"unknown marker {m}" for m in sorted(found_markers - wanted)]
    quoted_aliases = {at(i + 1)[1] for i in range(len(toks)) if word(i) == "AS" and at(i + 1)[0] == "quoted"}
    problems += [f'output column {c["name"]}: return it as AS {quoted(c["name"])}, with quotes'
                 for c in request["output_columns"] if quoted(c["name"]) not in quoted_aliases]
    return list(dict.fromkeys(problems))


# ---------- run it on made-up data ----------

def connect(csv_folder):
    """DuckDB with the synthetic tables loaded, then cut off from files and settings."""
    import duckdb

    con = duckdb.connect(":memory:")
    for csv in sorted(csv_folder.glob("*.csv")):
        path = str(csv).replace("'", "''")
        con.execute(f"CREATE TABLE {quoted(csv.stem)} AS SELECT * FROM read_csv_auto('{path}')")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def run(con, sql: str, binds: list) -> tuple[list[str], list[tuple]]:
    timer = threading.Timer(TIMEOUT_S, con.interrupt)
    timer.start()
    try:
        cursor = con.execute(sql, binds)
        return [d[0] for d in cursor.description], cursor.fetchall()
    finally:
        timer.cancel()


def same(a, b) -> bool:
    if a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return a == b
    try:
        return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)), abs(float(b)))
    except (TypeError, ValueError):
        return a == b


def fold(value):
    return value.upper() if isinstance(value, str) else value


def try_sql(sql: str, request: dict, rule_request: dict, params: list[dict], render, con) -> list[str]:
    """Problems found by running the query. rule_request / params: the same visual in the rules' own format."""
    import duckdb

    names, grain = [c["name"] for c in request["output_columns"]], len(request["grain"])
    try:
        got_names, rows = run(con, *render(sql, params, {}))
    except duckdb.InterruptException:
        return [f"the query takes longer than {TIMEOUT_S} seconds on 200 made-up rows"]
    except duckdb.Error as exc:
        return [f"the query does not run: {str(exc).splitlines()[0][:300]}"]
    if got_names != names:
        return [f"the query returns columns {got_names}, expected exactly {names}"]
    keys = [tuple(fold(v) for v in r[:grain]) for r in rows]
    if not grain and len(rows) != 1:
        return [f"a visual without groups needs exactly one row, got {len(rows)}"]
    if len(set(keys)) != len(keys):
        return [f"more than one row for the same {', '.join(request['grain'])}"]
    try:
        picks = slicer_picks(params, con)
        return check_filters(rows, rule_request) + check_slicers(sql, rule_request, params, picks, render, con) + \
            check_known_measures(sql, request, rule_request, params, [{}, *picks], render, con)
    except duckdb.Error as exc:
        return [f"the query does not run with a slicer value: {str(exc).splitlines()[0][:300]}"]


def check_filters(rows: list[tuple], rule_request: dict) -> list[str]:
    """A filter on a column the visual shows: no other value may appear."""
    visual, problems = rule_request["visual"], []
    for f in visual["filters"]:
        for i, column in enumerate(visual["group_by"]):
            allowed = {fold(v) for v in f["values"]}
            if list(column) == [f["table"], f["column"]] and any(fold(r[i]) not in allowed for r in rows):
                problems.append(f"the filter on {f['table']}[{f['column']}] is not applied")
    return problems


def by_key(rows: list[tuple], grain: int, column: int) -> dict:
    """{the row's group values: one of its numbers}"""
    return {tuple(fold(v) for v in r[:grain]): r[column] for r in rows}


def slicer_picks(params: list[dict], con) -> list[dict]:
    """One selection per slicer, with a value that exists in the made-up data: [{"store_region": ["East"]}]."""
    picks = []
    for p in params:
        _, values = run(con, f"SELECT MIN({p['sql']}) FROM {ident(p['table'])}", [])
        if values[0][0] is not None:
            picks.append({p["name"]: [values[0][0]]})
    return picks


def check_slicers(sql: str, rule_request: dict, params: list[dict], picks: list[dict], render, con) -> list[str]:
    """The query runs with each slicer picked. If the visual shows that column, only the picked value may remain."""
    group_by, problems = [list(g) for g in rule_request["visual"]["group_by"]], []
    by_name = {p["name"]: [p["table"], p["column"]] for p in params}
    for pick in picks:
        [(name, [picked])] = pick.items()
        _, rows = run(con, *render(sql, params, pick))
        if by_name[name] in group_by:
            i = group_by.index(by_name[name])
            if any(fold(r[i]) != fold(picked) for r in rows):
                problems.append(f"the slicer {{{{{name}}}}} does not filter: other values still show after picking one")
    return problems


def check_known_measures(sql: str, request: dict, rule_request: dict, params: list[dict], picks: list[dict], render,
                         con) -> list[str]:
    """Measures the rules can translate on their own must give the same numbers here, with and without a slicer."""
    visual, problems = rule_request["visual"], []
    if visual.get("other_fields") or visual.get("other_filters"):
        return []  # the rules cannot build this visual at all: nothing to compare with
    names, grain = [c["name"] for c in request["output_columns"]], len(request["grain"])
    for measure in visual["values"]:
        rule = translate_visual({**rule_request, "visual": {**visual, "values": [measure]}})
        if rule["status"] != "translated":
            continue
        column = names.index(output_name(measure))
        for pick in picks:
            expected = by_key(run(con, *render(rule["sql"], params, pick))[1], grain, grain)
            got = by_key(run(con, *render(sql, params, pick))[1], grain, column)
            wrong = [k for k in set(expected) | set(got) if not same(got.get(k), expected.get(k))]
            if wrong:
                when = f" when {next(iter(pick))} is picked" if pick else ""
                problems.append(f"[{measure}] differs from the rule library's result in {len(wrong)} rows{when}: "
                                f"its correct SQL is {rule['sql']}")
                break
    return problems
