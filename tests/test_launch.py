"""pbimig launch with a fake Claude Code: the command line it builds, usage recording, failures."""

import json
import sys
from pathlib import Path

import pytest

from pbimig import launch, main
from pbimig.migration_folder import create_migration

FIXTURE = Path(__file__).resolve().parents[1] / "evals" / "fixtures" / "dev" / "tiny_sales"
FAKE = '''import json, sys
from pathlib import Path
args = sys.argv[1:]
Path("logs/fake_args.json").write_text(json.dumps(args))
agent = args[args.index("--agent") + 1]
if agent == "report-writer" and "MODE" != "fail":
    Path("output/MIGRATION_REPORT.md").write_text("# Report\\n")
print(json.dumps({"type": "result", "is_error": "MODE" == "fail", "result": "done", "total_cost_usd": 0.25,
                  "duration_ms": 1200, "num_turns": 3, "usage": {"input_tokens": 10, "output_tokens": 5,
                  "cache_read_input_tokens": 90}}))
sys.exit(1 if "MODE" == "fail" else 0)
'''


@pytest.fixture
def folder(tmp_path):
    return create_migration("tiny", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                            tmp_path, golden=FIXTURE / "golden")


def fake(tmp_path: Path, mode: str) -> list[str]:
    script = tmp_path / f"fake_claude_{mode}.py"
    script.write_text(FAKE.replace("MODE", mode), encoding="utf-8")
    return [sys.executable, str(script)]


def test_a_whole_run_with_a_headless_session_per_ai_step(folder, tmp_path):
    result = launch.run_pipeline(folder, agent=launch.claude_agent(fake(tmp_path, "ok")))
    assert result["status"] == "done"
    args = json.loads((folder / "logs/fake_args.json").read_text(encoding="utf-8"))
    for flag in ("-p", "--output-format", "--setting-sources", "--strict-mcp-config", "--max-budget-usd"):
        assert flag in args
    assert args[args.index("--agent") + 1] == "report-writer" and args[args.index("--setting-sources") + 1] == "project"
    usage = json.loads((folder / "logs/usage.json").read_text(encoding="utf-8"))
    assert usage["sessions"] == 1 and usage["total_cost_usd"] == 0.25 and usage["input_tokens"] == 100
    assert json.loads((folder / "output/metrics.json").read_text(encoding="utf-8"))["usage"]["sessions"] == 1


def test_a_failing_session_is_recorded_and_retried_then_escalated(folder, tmp_path):
    result = launch.run_pipeline(folder, agent=launch.claude_agent(fake(tmp_path, "fail")))
    assert result["status"] == "escalated" and "report-writer" in result["detail"]
    usage = json.loads((folder / "logs/usage.json").read_text(encoding="utf-8"))
    assert usage["sessions"] == 3 and not any(c["ok"] for c in usage["calls"])


def test_missing_claude_program_escalates_at_once(folder):
    result = launch.run_launch(folder, claude=str(folder / "no-such-claude"))
    assert result["status"] == "escalated" and "could not start" in result["detail"]
    [call] = json.loads((folder / "logs/usage.json").read_text(encoding="utf-8"))["calls"]  # no pointless retries
    assert "could not start" in call["error"]


def test_not_signed_in_escalates_at_once_with_what_to_do(folder, tmp_path):
    script = tmp_path / "logged_out.py"
    script.write_text('import json\nprint(json.dumps({"is_error": True, "result": "Not logged in · Please run /login"}))'
                      '\nraise SystemExit(1)\n', encoding="utf-8")
    result = launch.run_pipeline(folder, agent=launch.claude_agent([sys.executable, str(script)]))
    assert result["status"] == "escalated" and "ANTHROPIC_API_KEY" in result["detail"]
    assert json.loads((folder / "logs/usage.json").read_text(encoding="utf-8"))["sessions"] == 1


def test_launch_cli_stops_where_asked(folder):
    assert main(["launch", "--folder", str(folder), "--until", "parse", "--claude", "unused"]) == 0
