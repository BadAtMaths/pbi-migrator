"""trace: scripts write their own events to logs/trace.jsonl (format: runtime/CLAUDE.md, "Trace everything").

The trace is how a run is graded, so the facts the scripts know (commands run, phase gates, routes, statuses,
warnings) are recorded by the scripts, not retold by the agent. Writing happens only inside a run: the folder's
state.json has a run_id (`pbimig state start`). Outside a run (tests, a builder trying a command) nothing is written.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

WATCHED = ("parsed", "output", "logs")  # where scripts write; logs/trace.jsonl itself is never an output


def run_id(folder: Path) -> str | None:
    try:
        return json.loads((folder / "state.json").read_text(encoding="utf-8")).get("run_id")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None


def emit(folder: Path, event: str, **fields) -> None:
    """Append one event. No-op outside a run."""
    rid = run_id(folder)
    if not rid:
        return
    record = {"event": event, "run_id": rid, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
    path = folder / "logs" / "trace.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def snapshot(folder: Path) -> dict:
    """(size, mtime) of every file a script may write, to list what a command changed."""
    files = {}
    for top in WATCHED:
        for p in (folder / top).rglob("*"):
            if p.is_file() and p.name != "trace.jsonl" and "__pycache__" not in p.parts:
                st = p.stat()
                files[p.relative_to(folder).as_posix()] = (st.st_size, st.st_mtime_ns)
    return files


def changed(before: dict, after: dict) -> tuple[list[str], list[str]]:
    """(files written or changed, files removed), sorted."""
    written = sorted(p for p, sig in after.items() if before.get(p) != sig)
    return written, sorted(set(before) - set(after))
