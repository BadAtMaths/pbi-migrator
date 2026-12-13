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
