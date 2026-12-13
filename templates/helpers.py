"""Helpers for generated Streamlit apps (copied into output/app/ by the tool; pages import from here).

This first version holds query rendering. Chart, format and caching helpers are added with the page template.
"""

import re

MARKER = re.compile(r"\{\{([a-z0-9_]+)\}\}")


def render(sql: str, params: list[dict], selections: dict) -> tuple[str, list]:
    """Replace each {{name}} marker of a generated query with the slicer condition.

    Nothing selected -> TRUE (no filter, like Power BI). Values selected -> `col IN (?, ?)`.
    Values are always BOUND (the `?`), never pasted into the SQL text: this is what keeps user
    input from changing the query. Text compares case-insensitively, like DAX.
    """
    specs = {p["name"]: p for p in params}
    unknown = set(selections) - set(specs)
    if unknown:
        raise ValueError(f"unknown parameters: {sorted(unknown)}")
    binds: list = []

    def condition(match: re.Match) -> str:
        name = match.group(1)
        if name not in specs:
            raise ValueError(f"query has marker {{{{{name}}}}} with no parameter spec")
        values = list(selections.get(name) or [])
        if not values:
            return "TRUE"
        spec = specs[name]
        binds.extend(values)
        if spec["text"]:
            return f"UPPER({spec['sql']}) IN ({', '.join('UPPER(?)' for _ in values)})"
        return f"{spec['sql']} IN ({', '.join('?' for _ in values)})"

    return MARKER.sub(condition, sql), binds


COMMENT_LINE = re.compile(r"^\s*--")
LEADING_WITH = re.compile(r"^WITH\s+", re.IGNORECASE)


def without_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not COMMENT_LINE.match(line)).strip()


def add_sources(sql: str, sources: str) -> str:
    """Real mode: put the table definitions of real_sources.sql in a WITH clause in front of a query.

    `sales` in the query then reads `SALES_DB.MART.SALES` with Power BI's column names. Nothing is created in
    Snowflake: it stays one read-only query. A query that already starts with WITH gets the sources merged in.
    """
    ctes = without_comments(sources)
    if not ctes:
        raise ValueError("real_sources.sql has no table definitions (run check-fields)")
    body = without_comments(sql)
    if re.match(r"^WITH\s+RECURSIVE\b", body, re.IGNORECASE):
        raise ValueError("WITH RECURSIVE queries are not supported in real mode")
    match = LEADING_WITH.match(body)
    if match:
        return f"WITH {ctes},\n{body[match.end():]}"
    return f"WITH {ctes}\n{body}"
