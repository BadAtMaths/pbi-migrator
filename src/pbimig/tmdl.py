"""Read TMDL (Tabular Model Definition Language) files into a simple tree of nodes.

TMDL is indentation based (tabs). Each line is one of:
    table Sales                      -> object declaration (kind + name)
    measure 'Total Sales' = SUM(...) -> declaration with an expression
    formatString: #,0                -> property (key: value)
    source =                         -> property whose expression continues on deeper lines
    isHidden                         -> flag (bare word)
    /// Some description             -> description of the next declaration
Child lines are indented one level deeper. A multi-line expression is indented at least two
levels deeper than its line, or wrapped in ``` fences.

Every node is a plain dict:
    {"kind", "name", "value", "expression", "description", "children", "file", "line"}
This module only builds the tree; parse_pbip.py decides what each kind means.
"""

import re
from pathlib import Path

PROPERTY = re.compile(r"^([A-Za-z_]\w*)\s*:\s*(.*)$")
PROPERTY_EXPR = re.compile(r"^([A-Za-z_]\w*)\s*=\s*(.*)$")
FENCE = "```"


def indent_of(line: str) -> int:
    """Indentation level: tabs count 1, groups of 4 spaces count 1."""
    stripped = line.lstrip("\t ")
    prefix = line[: len(line) - len(stripped)]
    return prefix.count("\t") + prefix.count(" ") // 4


def split_name(text: str) -> tuple[str, str]:
    """Split "'My Table' = expr" into ("My Table", "= expr"). Quoted names use '' for a quote."""
    text = text.strip()
    if text.startswith("'"):
        i, name = 1, []
        while i < len(text):
            if text[i] == "'" and text[i + 1 : i + 2] == "'":
                name.append("'")
                i += 2
            elif text[i] == "'":
                return "".join(name), text[i + 1 :].strip()
            else:
                name.append(text[i])
                i += 1
        return "".join(name), ""
    match = re.match(r"^(.*?)(\s*=.*)?$", text)
    return match.group(1).strip(), (match.group(2) or "").strip()


def new_node(kind, name=None, value=None, expression=None, file="", line=0) -> dict:
    return {"kind": kind, "name": name, "value": value, "expression": expression,
            "description": None, "children": [], "file": file, "line": line}


def parse_line(text: str, file: str, line_no: int) -> tuple[dict, str | None]:
    """Parse one stripped line. Returns (node, expression_start) where expression_start is
    the text after '=' when the line opens an expression, else None."""
    prop = PROPERTY.match(text)
    if prop and " " not in text.split(":", 1)[0]:
        return new_node(prop.group(1), value=prop.group(2).strip(), file=file, line=line_no), None
    prop_expr = PROPERTY_EXPR.match(text)
    if prop_expr:
        return new_node(prop_expr.group(1), file=file, line=line_no), prop_expr.group(2)
    kind, _, rest = text.partition(" ")
    if not rest:
        return new_node(kind, file=file, line=line_no), None  # bare flag or nameless object
    if kind == "ref":  # "ref table Sales": an ordering reference, keep it as kind "ref"
        return new_node("ref", name=rest.strip(), file=file, line=line_no), None
    name, after = split_name(rest)
    node = new_node(kind, name=name, file=file, line=line_no)
    return node, (after[1:].strip() if after.startswith("=") else None)


def read_expression(lines: list[str], i: int, base_indent: int, first: str) -> tuple[str, int]:
    """Collect an expression that starts with `first` (text after '='). Returns (expression, next index)."""
    if first.startswith(FENCE):
        body = []
        while i < len(lines) and lines[i].strip() != FENCE:
            body.append(lines[i])
            i += 1
        return dedent(body), i + 1
    body = [first] if first else []
    deeper = []
    while i < len(lines) and (not lines[i].strip() or indent_of(lines[i]) >= base_indent + 2):
        deeper.append(lines[i])
        i += 1
    while deeper and not deeper[-1].strip():  # trailing blank lines belong to the next object
        deeper.pop()
        i -= 1
    if deeper:
        body.append(dedent(deeper))
    return "\n".join(body).strip(), i


def dedent(lines: list[str]) -> str:
    levels = [indent_of(line) for line in lines if line.strip()]
    cut = min(levels) if levels else 0
    out = []
    for line in lines:
        rest = line
        for _ in range(cut):
            rest = rest[1:] if rest.startswith("\t") else (rest[4:] if rest.startswith("    ") else rest)
        out.append(rest.rstrip())
    return "\n".join(out).strip()


def parse_text(text: str, file: str = "") -> list[dict]:
    """Parse TMDL text into a list of top-level nodes."""
    lines = text.replace("\r\n", "\n").split("\n")
    roots: list[dict] = []
    stack: list[tuple[int, dict]] = []  # (indent, node) of open parents
    description: list[str] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        i += 1
        stripped = raw.strip()
        if not stripped:
            continue
        indent = indent_of(raw)
        if stripped.startswith("///"):
            description.append(stripped[3:].strip())
            continue
        node, expr_start = parse_line(stripped, file, i)
        if expr_start is not None:
            node["expression"], i = read_expression(lines, i, indent, expr_start)
        if description:
            node["description"] = "\n".join(description)
            description = []
        while stack and stack[-1][0] >= indent:
            stack.pop()
        (stack[-1][1]["children"] if stack else roots).append(node)
        stack.append((indent, node))
    return roots


def parse_file(path: Path) -> list[dict]:
    return parse_text(Path(path).read_text(encoding="utf-8-sig"), file=Path(path).name)


def prop(node: dict, key: str, default=None):
    """Value of a child property (key: value) or flag (bare word -> True)."""
    for child in node["children"]:
        if child["kind"] == key and child["name"] is None:
            if child["value"] is not None:
                return child["value"]
            return child["expression"] if child["expression"] is not None else True
    return default


def children(node: dict, kind: str) -> list[dict]:
    return [c for c in node["children"] if c["kind"] == kind]
