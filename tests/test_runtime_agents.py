"""The runtime's subagents and skill: the names the guard allows, the tools each may use, and the SQL rules the
translator is told, which must be exactly the ones ai_check applies."""

import importlib.util
import re
from pathlib import Path

import yaml

from pbimig import ai_check

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
spec = importlib.util.spec_from_file_location("guard", RUNTIME / ".claude" / "hooks" / "guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def front(path: Path) -> dict:
    _, head, _ = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(head)


AGENTS = {p.stem: front(p) for p in (RUNTIME / ".claude" / "agents").glob("*.md")}


def test_every_allowed_subagent_has_instructions_and_no_more():
    assert set(AGENTS) == guard.SUBAGENTS
    assert all(a["name"] == name and a["description"] for name, a in AGENTS.items())


def test_only_the_translator_runs_commands_and_nobody_reaches_out():
    tools = {name: {t.strip() for t in a["tools"].split(",")} for name, a in AGENTS.items()}
    assert "Bash" in tools["calc-translator"]
    assert all("Bash" not in t for name, t in tools.items() if name != "calc-translator")
    assert all(not t & {"WebFetch", "WebSearch", "Agent"} for t in tools.values())


def test_the_skill_lists_exactly_the_functions_the_check_allows():
    text = (RUNTIME / ".claude" / "skills" / "dax-to-sql" / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("- Only these functions", 1)[1].split("\n- ", 1)[0]
    assert set(re.findall(r"\b[A-Z][A-Z_]+\b", block.split("):", 1)[1])) == ai_check.FUNCTIONS


def test_runtime_texts_name_no_eval_case_or_fixture():
    texts = " ".join(p.read_text(encoding="utf-8") for p in RUNTIME.rglob("*.md")).lower()
    for hint in ("tiny_sales", "tinysales", "dax_cases", "ai_dax", "merge_cases", "expected_rows", "fixture"):
        assert hint not in texts
