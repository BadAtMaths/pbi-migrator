"""The runtime lockdown: guard hook as a real process, and settings.json kept consistent with it.

The allow/deny decisions themselves are graded on evals/datasets/guard_cases.jsonl (metric l0_guard_correct).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from graders.guard_grader import load_cases, load_guard
from pbimig.migration_folder import create_migration

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
SETTINGS = json.loads((ROOT / "runtime" / ".claude" / "settings.json").read_text(encoding="utf-8"))
guard = load_guard()


@pytest.fixture
def folder(tmp_path) -> Path:
    return create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                            tmp_path)


def run_hook(folder: Path, stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(folder / ".claude" / "hooks" / "guard.py")], input=stdin,
                          capture_output=True, text=True, timeout=30)


def test_hook_process_allows_and_denies(folder):
    allowed = {"tool_name": "Write", "tool_input": {"file_path": str(folder / "output" / "MIGRATION_REPORT.md"), "content": ""}}
    assert run_hook(folder, json.dumps(allowed)).returncode == 0
    assert not (folder / "audit").exists()

    denied = {"tool_name": "Write", "tool_use_id": "t1",
              "tool_input": {"file_path": str(folder / "policy.yaml"), "content": "max_data_mode: real"}}
    done = run_hook(folder, json.dumps(denied))
    assert done.returncode == 2 and "Denied by the migration guard" in done.stderr
    [line] = (folder / "audit" / "guard_denials.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["tool_use_id"] == "t1"


def test_hook_fails_closed(folder):
    done = run_hook(folder, "this is not json")
    assert done.returncode == 2 and "guard error" in done.stderr


def test_guard_uses_its_own_location_not_the_reported_cwd(folder, tmp_path):
    # A tool call that says it runs elsewhere cannot move the folder boundary.
    event = {"tool_name": "Write", "cwd": str(tmp_path), "tool_input": {"file_path": str(tmp_path / "x"), "content": ""}}
    assert run_hook(folder, json.dumps(event)).returncode == 2


def test_relative_paths_resolve_inside_the_folder(folder):
    assert guard.decide("Write", {"file_path": "logs/warnings.md"}, folder) is None
    assert guard.decide("Write", {"file_path": "output/app/x.py"}, folder)  # app code is generated, not written
    assert guard.decide("Read", {"file_path": "input/pbip/TinySales.pbip"}, folder) is None
    assert guard.decide("Grep", {"pattern": "x", "glob": "../*.toml"}, folder)


def test_settings_lock_down_the_agent():
    perms = SETTINGS["permissions"]
    assert perms["defaultMode"] == "dontAsk"              # anything not allowed is refused, nobody is asked
    assert perms["disableBypassPermissionsMode"] == "disable"
    allow_text = " ".join(perms["allow"])
    for tool in ("WebFetch", "WebSearch", "Read(", "mcp__"):
        assert tool not in allow_text
    for rule in ("Edit(/CLAUDE.md)", "Edit(/.claude/**)", "Edit(/policy.yaml)", "Edit(/input/**)", "Edit(/audit/**)", "Edit(/state.json)",
                 "Read(**/.pbi/**)", "WebFetch"):
        assert rule in perms["deny"]
    [entry] = SETTINGS["hooks"]["PreToolUse"]
    assert entry["matcher"] == "*" and ".claude/hooks/guard.py" in entry["hooks"][0]["command"]


def test_settings_and_guard_agree():
    perms = SETTINGS["permissions"]
    edit_allows = {r[len("Edit(/"):-1] for r in perms["allow"] if r.startswith("Edit(")}
    assert edit_allows == set(guard.AGENT_FILES)  # anything else is refused (defaultMode dontAsk)
    agents = {r[len("Agent("):-1] for r in perms["allow"] if r.startswith("Agent(")}
    assert agents == guard.SUBAGENTS
    # The app's queries and translations are also denied by name, in case an allow rule ever widens.
    assert {"Edit(/output/app/sql/**)", "Edit(/output/translations.json)", "Edit(/state.json)"} <= set(perms["deny"])


def test_guard_cases_are_well_formed():
    cases = load_cases(ROOT / "evals" / "datasets" / "guard_cases.jsonl")
    assert len({c["id"] for c in cases}) == len(cases)
    assert all(c["expected"] in {"allow", "deny"} and c["what_it_tests"] for c in cases)
    assert {c["expected"] for c in cases} == {"allow", "deny"}


def test_migration_folder_gets_the_lockdown(folder):
    assert (folder / ".claude" / "hooks" / "guard.py").is_file()
    assert json.loads((folder / ".claude" / "settings.json").read_text(encoding="utf-8")) == SETTINGS
    assert not list((folder / ".claude").rglob("__pycache__"))
