"""Find what a DAX expression refers to: Table[Column] / Table[Measure], [Measure], and bare table names.

Comments and string literals are removed first, so text like "// uses [Old Measure]" or
"[not a ref]" inside quotes never creates a dependency. Resolving a name to a measure or a
column needs the model, so that happens in parse_pbip.py.
"""

import re

QUALIFIED = re.compile(r"('(?:[^']|'')+'|[A-Za-z_][\w.]*)\s*\[([^\]]+)\]")
UNQUALIFIED = re.compile(r"\[([^\]]+)\]")


def strip_comments_and_strings(dax: str) -> str:
    """Replace comments with a space and string contents with an empty string ""."""
    out, i, n = [], 0, len(dax)
    while i < n:
        two = dax[i : i + 2]
        if two == "//" or two == "--":
            end = dax.find("\n", i)
            i = n if end == -1 else end
            out.append(" ")
        elif two == "/*":
            end = dax.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
        elif dax[i] == '"':
            i += 1
            while i < n:
                if dax[i] == '"' and dax[i + 1 : i + 2] == '"':
                    i += 2
                elif dax[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            out.append('""')
        else:
            out.append(dax[i])
            i += 1
    return "".join(out)


def unquote_table(name: str) -> str:
    return name[1:-1].replace("''", "'") if name.startswith("'") else name


def extract_refs(dax: str, table_names: list[str] | None = None) -> dict:
    """Return {"qualified": [(table, name)], "unqualified": [name], "tables": [table]}, sorted and unique."""
    code = strip_comments_and_strings(dax or "")
    qualified = {(unquote_table(t), n.strip()) for t, n in QUALIFIED.findall(code)}
    without_qualified = QUALIFIED.sub(" ", code)
    unqualified = {n.strip() for n in UNQUALIFIED.findall(without_qualified)}
    bare_code = UNQUALIFIED.sub(" ", without_qualified)  # so "[sales]" is never read as table "sales"
    tables = set()
    for table in table_names or []:
        # A bare table reference: 'Table Name' or TableName, not followed by "[" (column) or "(" (function).
        pattern = rf"(?:'{re.escape(table.replace(chr(39), chr(39) * 2))}'|(?<![\w'.]){re.escape(table)}(?![\w']))(?!\s*[\[(])"
        if re.search(pattern, bare_code):
            tables.add(table)
    return {"qualified": sorted(qualified), "unqualified": sorted(unqualified), "tables": sorted(tables)}
