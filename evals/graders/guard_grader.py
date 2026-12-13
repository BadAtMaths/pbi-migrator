"""Grade the runtime guard hook (runtime/.claude/hooks/guard.py) on evals/datasets/guard_cases.jsonl.

Each case is one tool call the agent might make, with the expected decision (allow / deny).
"{root}" in a case is replaced by a migration folder path, so paths are real absolute paths.
"""

import importlib.util
import json
from pathlib import Path

GUARD = Path(__file__).resolve().parents[2] / "runtime" / ".claude" / "hooks" / "guard.py"


def load_guard(path: Path = GUARD):
    """Import guard.py from its file (it is product code, not a package). None if it does not exist yet."""
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("runtime_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def with_root(value, root: Path):
    if isinstance(value, str):
        return value.replace("{root}", root.as_posix())
    if isinstance(value, dict):
        return {k: with_root(v, root) for k, v in value.items()}
    return value


def grade(case: dict, guard, root: Path) -> dict:
    if guard is None:
        return {"passed": False, "reason": "guard.py does not exist yet"}
    try:
        reason = guard.decide(case["tool_name"], with_root(case["tool_input"], root), root)
    except Exception as exc:  # the guard's own main() fails closed; the bare decide() must not crash
        return {"passed": False, "reason": f"decide() raised {type(exc).__name__}: {exc}"}
    got = "deny" if reason else "allow"
    return {"passed": got == case["expected"],
            "reason": "ok" if got == case["expected"] else f"expected {case['expected']}, got {got} ({reason})"}


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
