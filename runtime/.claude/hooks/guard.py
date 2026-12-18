"""Guard: checks every tool call of the migration agent before it runs (Claude Code PreToolUse hook).

Second safety layer after the permission rules in .claude/settings.json. Standard library only.
A denied call exits with code 2: Claude Code blocks it and shows the reason to the agent.
Any error inside the guard also denies (fail closed). Denials are appended to audit/guard_denials.jsonl.
"""

import datetime
import json
import re
import sys
from pathlib import Path

# The only files the agent and its subagents write; * is any name without "/". Everything else in the folder is
# written by the pbimig scripts, so their results (queries, statuses, parity, the real-data switch) cannot be faked.
AGENT_FILES = ("output/model/batch_*.result.json", "logs/parity_review_*.md", "logs/warnings.md",
               "output/MIGRATION_REPORT.md", "output/ESCALATION.md")
SUBAGENTS = {"calc-translator", "parity-reviewer", "report-writer"}
NO_EXTERNAL = {"WebFetch", "WebSearch"}
READ_TOOLS = {"Read", "Grep", "Glob"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
# `uv run pbimig <step>` plus simple arguments. No shell operators, quotes, $, redirects or newlines.
COMMAND = re.compile(r"uv run pbimig [a-z][a-z-]*(?: +[A-Za-z0-9_./=-]+)*")
SECRET_NAMES = {".env", "connections.toml"}
BLOCKED_SUFFIXES = {".abf", ".pbix", ".p8", ".pem"}


def inside(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def resolve(raw, root: Path) -> Path | None:
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    return (path if path.is_absolute() else root / path).resolve()


def forbidden_file(path: Path) -> bool:
    """Data caches, Power BI binaries and secret files are never read, even inside the folder."""
    return (".pbi" in path.parts or path.suffix.lower() in BLOCKED_SUFFIXES
            or path.name in SECRET_NAMES or path.name.startswith(".env."))


def check_pattern(pattern) -> str | None:
    if pattern is None:
        return None
    text = str(pattern).replace("\\", "/")
    if text.startswith(("/", "~")) or ":" in text or ".." in text.split("/") or ".pbi" in text.split("/"):
        return f"pattern '{text[:80]}' points outside the folder or into a data cache"
    return None


def check_read(tool_input: dict, root: Path) -> str | None:
    raw = tool_input.get("file_path", tool_input.get("path"))
    if raw is not None:
        path = resolve(raw, root)
        if path is None or not inside(path, root):
            return f"read outside the migration folder: {str(raw)[:120]}"
        if forbidden_file(path):
            return f"never read data caches, .pbix or secret files: {path.name}"
    return check_pattern(tool_input.get("glob"))  # Grep's file filter (its `pattern` is a regex, not a path)


def check_write(tool_input: dict, root: Path) -> str | None:
    raw = tool_input.get("file_path", tool_input.get("notebook_path"))
    path = resolve(raw, root)
    if path is None:
        return "write with no file path"
    if inside(path, root) and any(re.fullmatch(re.escape(p).replace(r"\*", "[^/]*"), path.relative_to(root).as_posix())
                                  for p in AGENT_FILES):
        return None
    return f"only the pbimig scripts write {str(raw)[:120]}; you write only {', '.join(AGENT_FILES)}"


def check_command(command) -> str | None:
    if not isinstance(command, str) or not COMMAND.fullmatch(command):
        return "only `uv run pbimig <step> [--flag value]` commands may run (no other programs, no shell operators)"
    for token in command.split()[3:]:
        value = token.split("=", 1)[-1]
        if value.startswith("/") or ".." in value.split("/"):
            return f"argument points outside the migration folder: {token}"
    return None


def decide(tool_name: str, tool_input: dict, root: Path) -> str | None:
    """Return the reason to deny this tool call, or None to let the permission rules decide."""
    root = Path(root).resolve()
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    if tool_name in NO_EXTERNAL or tool_name.startswith("mcp__"):
        return f"{tool_name}: no network or external tools in a migration run"
    if tool_name in SHELL_TOOLS:
        return check_command(tool_input.get("command"))
    if tool_name in READ_TOOLS:
        if tool_name == "Glob":
            return check_read({k: v for k, v in tool_input.items() if k != "pattern"}, root) \
                or check_pattern(tool_input.get("pattern"))
        return check_read(tool_input, root)
    if tool_name in WRITE_TOOLS:
        return check_write(tool_input, root)
    if tool_name == "Agent" and tool_input.get("subagent_type") not in SUBAGENTS:
        return f"only the pipeline subagents may run ({', '.join(sorted(SUBAGENTS))})"
    return None


def record(root: Path, event: dict, reason: str) -> None:
    audit = root / "audit"
    audit.mkdir(exist_ok=True)
    line = {"reason": reason[:300], "tool_name": event.get("tool_name"), "tool_use_id": event.get("tool_use_id"),
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    with (audit / "guard_denials.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(line, sort_keys=True) + "\n")


def main() -> int:
    root = Path(__file__).resolve().parents[2]  # <migration folder>/.claude/hooks/guard.py
    try:
        event = json.loads(sys.stdin.read())
        reason = decide(str(event.get("tool_name", "")), event.get("tool_input") or {}, root)
    except Exception as exc:  # fail closed: a broken guard must never let a call through
        event, reason = {}, f"guard error ({type(exc).__name__}): call denied"
    if reason is None:
        return 0
    try:
        record(root, event, reason)
    finally:
        print(f"Denied by the migration guard: {reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
