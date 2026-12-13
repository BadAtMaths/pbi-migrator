"""Phase 0 gate: are the inputs complete and safe to start a migration?

    uv run pbimig preflight [--folder .]

Checks (each one passed / failed with a sentence a human can act on):
    layout       the folder was made by scripts/new_migration.py (CLAUDE.md, .claude/, policy, config, state)
    pbip         a PBIP with TMDL + PBIR definitions; no .pbix; no .pbi/ data cache copied in
    policy       policy.yaml is valid
    config       input/migration_config.yaml is valid
    golden       every golden file listed in the config exists; real mode needs at least one
    snowflake    only when the policy allows real data: the connection works with the expected account + role
Writes logs/preflight.json (no timestamps, stable order). Exit code 0 = all passed, 1 = a check failed.
"""

import json
import logging
import shutil
import subprocess
from pathlib import Path

from pbimig.migration_config import validate_config
from pbimig.parse_pbip import ParseError, find_definitions
from pbimig.policy import validate_policy
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
LAYOUT = ["CLAUDE.md", ".claude/settings.json", "policy.yaml", "input/migration_config.yaml", "state.json",
          "templates"]
SNOW_TIMEOUT_S = 60  # unattended runs must never hang on a login prompt


def check(check_id: str, problems: list[str], ok_detail: str = "ok") -> dict:
    return {"id": check_id, "passed": not problems, "detail": "; ".join(problems) if problems else ok_detail}


def check_layout(folder: Path) -> dict:
    missing = [p for p in LAYOUT if not (folder / p).exists()]
    return check("layout", [f"missing {', '.join(missing)} (create the folder with scripts/new_migration.py)"]
                 if missing else [])


def check_pbip(folder: Path) -> dict:
    inputs = folder / "input"
    problems = []
    if inputs.is_dir() and any(inputs.rglob("*.pbix")):
        problems.append("a .pbix file is in input/: only the PBIP definition files may be there")
    if inputs.is_dir() and any(p.is_dir() for p in inputs.rglob(".pbi")):
        problems.append("a .pbi/ data cache is in input/ (it can hold data rows): recreate the folder "
                        "with scripts/new_migration.py, which leaves caches out")
    try:
        find_definitions(inputs / "pbip")
    except ParseError as exc:
        problems.append(str(exc))
    return check("pbip", problems)


def load_and_validate(check_id: str, path: Path, validate) -> tuple[dict, dict | None]:
    try:
        data = load_yaml(path)
    except InputError as exc:
        return check(check_id, [str(exc)]), None
    problems = validate(data)
    return check(check_id, problems), (None if problems else data)


def check_golden(folder: Path, config: dict | None, policy: dict | None) -> dict:
    if config is None or policy is None:
        return check("golden", ["skipped: needs a valid policy and config"])
    entries = config.get("golden", [])
    missing = [e["file"] for e in entries if not (folder / "input" / "golden" / e["file"]).is_file()]
    problems = [f"golden files listed in the config but not in input/golden/: {', '.join(missing)}"] if missing else []
    if policy["max_data_mode"] == "real" and not entries:
        problems.append("real mode needs at least one golden CSV: without one, parity can never be verified")
    return check("golden", problems, f"{len(entries)} golden file(s)")


def check_snowflake(policy: dict | None, run=subprocess.run) -> dict:
    if policy is None:
        return check("snowflake", ["skipped: needs a valid policy"])
    if policy["max_data_mode"] != "real":
        return check("snowflake", [], f"skipped: max_data_mode is {policy['max_data_mode']} (no Snowflake access)")
    sf = policy["snowflake"]
    if shutil.which("snow") is None and run is subprocess.run:
        return check("snowflake", ["Snowflake CLI (snow) not found on PATH"])
    cmd = ["snow", "connection", "test", "--connection", sf["connection"], "--format", "json"]
    try:
        done = run(cmd, capture_output=True, text=True, timeout=SNOW_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return check("snowflake", [f"connection test timed out after {SNOW_TIMEOUT_S}s (browser login? "
                                   "unattended runs need key-pair auth)"])
    if done.returncode != 0:
        return check("snowflake", [f"connection '{sf['connection']}' failed: {(done.stderr or '').strip()[:300]}"])
    info = connection_info(done.stdout)
    problems = [f"connected {key} is '{info.get(key)}', policy expects '{sf[key]}'"
                for key in ("account", "role") if str(info.get(key, "")).upper() != sf[key].upper()]
    return check("snowflake", problems, f"connection '{sf['connection']}' ok (account and role match)")


def connection_info(stdout: str) -> dict:
    """`snow connection test --format json` output -> {lower-case key: value}. Accepts a dict or key/value rows."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, list):
        data = {row.get("key"): row.get("value") for row in data if isinstance(row, dict)}
    return {str(k).lower(): v for k, v in data.items()} if isinstance(data, dict) else {}


def run_preflight(folder: Path, run=subprocess.run) -> dict:
    policy_check, policy = load_and_validate("policy", folder / "policy.yaml", validate_policy)
    config_check, config = load_and_validate("config", folder / "input" / "migration_config.yaml", validate_config)
    checks = [check_layout(folder), check_pbip(folder), policy_check, config_check,
              check_golden(folder, config, policy), check_snowflake(policy, run)]
    result = {"checks": checks, "passed": all(c["passed"] for c in checks)}
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / "preflight.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                                    encoding="utf-8", newline="\n")
    for c in checks:
        (log.info if c["passed"] else log.error)("preflight %-10s %s: %s", c["id"],
                                                 "passed" if c["passed"] else "FAILED", c["detail"])
    return result
