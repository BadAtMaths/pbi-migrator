"""DAX pattern library: known DAX shapes -> SQL, in plain code (CLAUDE.md "Deterministic first").

    translate_visual(request) -> {"status": "translated" | "blocked" | "no_rule",
                                  "sql": str | None, "reason": str, "translated_by": "rule" | "none"}

Order: blocked check first (blocked.yaml), then the rules. "no_rule" means: send to the AI
translator. The library never guesses: a partial match is "no_rule".
Grow it over time: every translation the AI gets right repeatedly should become a rule here.
"""

from pbimig.dax_rules.blocked import blocked_in_chain
from pbimig.dax_rules.dax_parser import DaxSyntaxError
from pbimig.dax_rules.query import build_query
from pbimig.dax_rules.to_sql import NoRule


def translate_visual(request: dict) -> dict:
    for name in request["visual"].get("values", []):
        reason = blocked_in_chain(name, request["measures"])
        if reason:
            return {"status": "blocked", "sql": None, "reason": f"[{name}]: {reason}", "translated_by": "none"}
    try:
        sql = build_query(request)
    except (NoRule, DaxSyntaxError, RecursionError) as exc:
        return {"status": "no_rule", "sql": None, "reason": str(exc) or type(exc).__name__, "translated_by": "none"}
    return {"status": "translated", "sql": sql, "reason": "rule library", "translated_by": "rule"}
