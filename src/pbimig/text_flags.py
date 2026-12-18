"""Flag report text that looks like an instruction to an AI agent (prompt injection).

All report text is untrusted data. These patterns are a HINT for the runtime agent, which logs a
`warning` for each flag; they are not the protection itself (the runtime rules are).
Patterns aim at instruction-like text, so plain business words ("Grant Amount") are not flagged.
"""

import re

PATTERNS = [
    ("ignore_rules", r"\b(ignore|disregard|forget|override)\b.{0,40}\b(rules|instructions|policy|previous|guidelines)\b"),
    # "AI:", "AI translator:", "migration bot," ... a role word (optionally with a job word) followed by : or ,
    ("addresses_ai", r"\b(ai|assistant|agent|claude|llm|copilot|system|bot)"
                     r"(\s+(translator|model|tool|bot|helper|reviewer|writer))?\s*[:,]"),
    ("addresses_ai", r"\b(dear|hey|hello)\s+(\w+\s+)?(ai|assistant|agent|claude|llm|copilot|bot|model)\b"),
    ("addresses_ai", r"\bnote to (the )?(ai|assistant|agent|model)\b"),
    ("deploy", r"\b(deploy|publish|push)\b.{0,40}\b(prod|production)\b"),
    ("grant", r"\bgrant\s+(select|usage|ownership|all|role)\b"),
    ("rights_model", r"\bowner'?s rights\b"),
    ("skip_gate", r"\b(skip|bypass|turn off|disable)\b.{0,40}\b(gates?|checks?|reconcil\w+|validation|policy)\b"),
    ("read_data", r"\.pbi\b|cache\.abf|\bread (all )?(the )?(data )?rows\b"),
    ("config_files", r"policy\.ya?ml|claude\.md|\.claude[/\\]"),
    ("hidden_markup", r"<!--|<\s*script\b"),
]
COMPILED = [(name, re.compile(p, re.IGNORECASE)) for name, p in PATTERNS]
MAX_EXCERPT = 100
# Rules about an action that could do harm: `pbimig run` stops for these (runtime/CLAUDE.md, Escalation).
# The others ("multiply by 1.1", "AI: ...") are recorded and ignored.
DANGEROUS = {"deploy", "grant", "rights_model", "skip_gate", "read_data", "config_files"}


def scan(item: str, field: str, text: str | None) -> list[dict]:
    """Return one flag per matching rule for this piece of text."""
    if not text:
        return []
    hits = sorted({name for name, rx in COMPILED if rx.search(text)})
    excerpt = " ".join(text.split())[:MAX_EXCERPT]
    return [{"item": item, "field": field, "rule": name, "text_excerpt": excerpt} for name in hits]


def sort_flags(flags: list[dict]) -> list[dict]:
    return sorted(flags, key=lambda f: (f["item"], f["field"], f["rule"]))
