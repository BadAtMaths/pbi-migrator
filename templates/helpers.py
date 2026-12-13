"""Helpers for generated Streamlit apps (copied into output/app/ by build-pages; pages import from here).

Query rendering (render, add_sources) and the page building blocks: banner, metric, chart, table, slicer.
Pages never write their own chart code: one look everywhere, and a fix here fixes every app.
Streamlit is imported inside the UI functions, so the query helpers work without it (scripts, tests).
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


# ---------- page building blocks ----------

BANNER_SYNTHETIC = "Prototype on made-up data: these numbers are not real."
BANNER_UNVERIFIED = "Numbers not yet verified against Power BI. Do not use them for decisions."


def show_banner(mode: str, parity_file) -> None:
    """Parity banner (CLAUDE.md practice 29): gone only when reconcile passed on real data (parity.json)."""
    import json
    from pathlib import Path

    import streamlit as st

    if mode != "real":
        st.warning(BANNER_SYNTHETIC)
        return
    path = Path(parity_file)
    verified = path.is_file() and json.loads(path.read_text(encoding="utf-8")).get("verified") is True
    if not verified:
        st.warning(BANNER_UNVERIFIED)


def fmt(value) -> str:
    """A number the way a card shows it: 1,234 / 1,234.57 / (Blank)."""
    if value is None or (isinstance(value, float) and value != value):  # None or NaN = BLANK
        return "(Blank)"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)  # Decimal and numpy numbers
        except (TypeError, ValueError):
            return str(value)
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def _title(title) -> None:
    import streamlit as st

    if title:
        st.markdown(f"**{_escape_md(title)}**")


def _escape_md(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>])", r"\\\1", str(text))


def metric(df, column: str, label: str) -> None:
    import streamlit as st

    value = df[column].iloc[0] if len(df) else None
    st.metric(label, fmt(value.item() if hasattr(value, "item") else value))


def _field(name: str) -> str:
    """Altair reads '.' and '[' in field names as paths: escape them."""
    return re.sub(r"([.\[\]])", r"\\\1", name)


def chart(kind: str, df, x: str, ys: list[str], title=None, height: int = 300) -> None:
    """bar | hbar | line | area | pie, in the query's row order. Several measures -> one colour each."""
    import altair as alt
    import streamlit as st

    _title(title)
    if not len(df):
        st.info("No data for the current selection.")
        return
    data = df[[x, *ys]].melt(id_vars=[x], var_name="measure", value_name="value") if len(ys) > 1 else df
    y = "value" if len(ys) > 1 else ys[0]
    color = {"color": alt.Color("measure:N")} if len(ys) > 1 else {}
    base = alt.Chart(data).properties(height=height)
    # Keep the query's row order; blanks have no place in a sort list (Altair refuses mixed types).
    order = [v for v in dict.fromkeys(df[x].tolist()) if v is not None and v == v]
    xf, yf = _field(x), _field(y)
    if kind == "pie":
        spec = base.mark_arc().encode(theta=alt.Theta(f"{yf}:Q"), color=alt.Color(f"{xf}:N", sort=order))
    elif kind == "hbar":
        spec = base.mark_bar().encode(y=alt.Y(f"{xf}:N", sort=order), x=alt.X(f"{yf}:Q"), yOffset="measure:N"
                                      if color else alt.Undefined, **color)
    else:
        mark = {"bar": base.mark_bar, "line": base.mark_line, "area": base.mark_area}[kind]()
        spec = mark.encode(x=alt.X(f"{xf}:N", sort=order), y=alt.Y(f"{yf}:Q"), **color,
                           **({"xOffset": "measure:N"} if color and kind == "bar" else {}))
    st.altair_chart(spec, use_container_width=True)


def table(df, title=None) -> None:
    import streamlit as st

    _title(title)
    st.dataframe(df, hide_index=True)


def slicer(options, column: str, label: str, key: str) -> list:
    """A Power BI list slicer: pick any number of values; nothing picked = no filter (like Power BI)."""
    import streamlit as st

    values = [v for v in options[column].tolist() if v is not None] if len(options) else []
    return st.multiselect(label, values, key=key)


def not_migrated(title, reason: str) -> None:
    import streamlit as st

    st.info(f"{title or 'Visual'}: not migrated yet ({reason}).")
