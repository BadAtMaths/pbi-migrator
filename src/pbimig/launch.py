"""launch: run a migration unattended (Linux server or a builder's machine).

    uv run pbimig launch [--folder .] [--until PHASE] [--claude PATH] [--model NAME] [--max-usd 3]

`pbimig run` drives every phase as usual; each AI step it waits for becomes one headless Claude Code session here,
started in the migration folder with the named subagent (`claude -p --agent <name>`). The session loads only the
folder's own settings (its permissions and guard hook), no personal settings and no MCP servers.
Each session's cost, tokens and outcome are appended to logs/usage.json (read by `pbimig metrics`).
On Linux, Claude Code reads ANTHROPIC_API_KEY from the environment: no browser login.
"""

import json
import logging
import os
import subprocess
from pathlib import Path

from pbimig.run import AgentUnavailable, run_pipeline

log = logging.getLogger(__name__)
USAGE = "logs/usage.json"
TIMEOUT_S = 30 * 60
# Errors no retry can fix, and what a human must do about them.
UNAVAILABLE = {"not logged in": "Claude Code is not signed in: set ANTHROPIC_API_KEY (or sign in once with `claude`)",
               "invalid api key": "the Claude API key is not valid: check ANTHROPIC_API_KEY",
               "credit balance": "the Claude account has no credit left",
               "could not start": "Claude Code is not installed here: install it or pass --claude / PBIMIG_CLAUDE"}
REMINDER = ("You were started for one task of an unattended migration. Do only that task, as your agent instructions "
            "say, then stop. Nobody will answer questions.")


def prompt(task: dict) -> str:
    return (f"Task for {task['agent']}. Read: {', '.join(task['input_files'])}. "
            f"Write: {', '.join(task['output_files'])}.")


def command(claude: list[str], task: dict, model: str | None, max_usd: float) -> list[str]:
    argv = [*claude, "-p", prompt(task), "--agent", task["agent"], "--output-format", "json",
            "--setting-sources", "project", "--strict-mcp-config", "--no-session-persistence",
            "--max-budget-usd", f"{max_usd:g}", "--append-system-prompt", REMINDER]
    return argv + (["--model", model] if model else [])


def record(folder: Path, entry: dict) -> None:
    """Append one session to logs/usage.json; the totals are recomputed from the list."""
    path = folder / USAGE
    try:
        calls = json.loads(path.read_text(encoding="utf-8"))["calls"]
    except (OSError, ValueError, KeyError, TypeError):
        calls = []
    calls.append(entry)
    total = {"calls": calls, "sessions": len(calls),
             "total_cost_usd": round(sum(c.get("cost_usd") or 0 for c in calls), 4),
             "input_tokens": sum(c.get("input_tokens") or 0 for c in calls),
             "output_tokens": sum(c.get("output_tokens") or 0 for c in calls)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(total, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def session_entry(task: dict, done: subprocess.CompletedProcess | None, error: str | None) -> dict:
    out = {}
    if done is not None:
        try:
            out = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {}
        except (ValueError, IndexError):
            out = {}
        if not isinstance(out, dict):
            out = {}
    usage = out.get("usage") or {}
    failed = error or (done.returncode != 0 or out.get("is_error")) and \
        f"exit {done.returncode}: {(out.get('result') or done.stderr or '')[:300]}"
    return {"agent": task["agent"], "output_files": task["output_files"], "ok": not failed, "error": failed or None,
            "cost_usd": out.get("total_cost_usd"), "duration_ms": out.get("duration_ms"), "turns": out.get("num_turns"),
            "input_tokens": sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                            "cache_read_input_tokens")),
            "output_tokens": usage.get("output_tokens")}


def claude_agent(claude: list[str], model: str | None = None, max_usd: float = 3.0, timeout_s: int = TIMEOUT_S):
    """The `agent` for run_pipeline: one headless session per task. What it wrote is judged by the run, not here."""
    def agent(task: dict, folder: Path) -> None:
        done, error = None, None
        try:
            done = subprocess.run(command(claude, task, model, max_usd), cwd=folder, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout_s, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            error = f"no answer after {timeout_s} s"
        except OSError as exc:
            error = f"Claude Code could not start ({claude[0]}): {exc}"
        entry = session_entry(task, done, error)
        record(folder, entry)
        if not entry["ok"]:
            fatal = next((what for key, what in UNAVAILABLE.items() if key in entry["error"].lower()), None)
            if fatal:
                raise AgentUnavailable(f"{fatal} ({entry['error'][:200]})")
            raise RuntimeError(f"{task['agent']}: {entry['error']}")
        log.info("launch: %s done (%s turns, $%s)", task["agent"], entry["turns"], entry["cost_usd"])
    return agent


def run_launch(folder: Path, until: str | None = None, claude: str | None = None, model: str | None = None,
               max_usd: float = 3.0) -> dict:
    exe = claude or os.environ.get("PBIMIG_CLAUDE") or "claude"
    return run_pipeline(folder, agent=claude_agent([exe], model, max_usd), until=until)
