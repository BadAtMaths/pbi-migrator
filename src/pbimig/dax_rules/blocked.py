"""Check measures against blocked.yaml before any translation is attempted.

Works on text (comments and strings removed), so it still blocks when the parser cannot read
the expression. Follows measure references, so a measure built on a blocked one is blocked too.
"""

import re
from functools import lru_cache
from pathlib import Path

import yaml

from pbimig.dax_refs import extract_refs, strip_comments_and_strings


@lru_cache(maxsize=1)
def blocked_config() -> dict:
    return yaml.safe_load((Path(__file__).parent / "blocked.yaml").read_text(encoding="utf-8"))


def call_spans(code: str, function: str) -> list[str]:
    """Text inside each FUNCTION( ... ) call, found by matching parentheses."""
    spans = []
    for m in re.finditer(rf"\b{function}\s*\(", code, re.IGNORECASE):
        depth, i = 1, m.end()
        while i < len(code) and depth:
            depth += {"(": 1, ")": -1}.get(code[i], 0)
            i += 1
        spans.append(code[m.end(): i - 1])
    return spans


def blocked_reason(expression: str) -> str | None:
    """Reason this single expression is blocked, or None."""
    code = strip_comments_and_strings(expression or "")
    config = blocked_config()
    for function, reason in config["functions"].items():
        if re.search(rf"\b{function}\s*\(", code, re.IGNORECASE):
            return reason
    for iterator in config["userelationship_iterators"]:
        if any(re.search(r"\bUSERELATIONSHIP\s*\(", span, re.IGNORECASE) for span in call_spans(code, iterator)):
            return f"USERELATIONSHIP inside the iterator {iterator} is blocked by default"
    return None


def blocked_in_chain(name: str, measures: dict[str, str], seen: set | None = None) -> str | None:
    """Check a measure and every measure it references (directly or indirectly)."""
    seen = seen if seen is not None else set()
    if name in seen or name not in measures:
        return None
    seen.add(name)
    reason = blocked_reason(measures[name])
    if reason:
        return reason if not seen - {name} else f"{reason} (via measure [{name}])"
    refs = extract_refs(measures[name])
    for ref in refs["unqualified"] + [n for _, n in refs["qualified"]]:
        reason = blocked_in_chain(ref, measures, seen)
        if reason:
            return reason
    return None
