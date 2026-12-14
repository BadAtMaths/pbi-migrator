"""cutover: phase 5 in one command, plain code. Switches the app from synthetic to real data, and nothing else.

    uv run pbimig cutover
Steps, each must pass before the next runs (logs/cutover.json records them):
    app         the generated app exists (build-pages ran): output/app/data_layer.py with a MODE line
    data_mode   policy.yaml allows real data (refused here, before any Snowflake query)
    field_check check-fields with metadata read from Snowflake (also writes output/app/real_sources.sql)
    policy      check-policy --phase cutover (read tables, blocked required items, and every plan check again)
    mode        MODE = "real" in output/app/data_layer.py: the only change to the app (practice 8)
A refused cutover leaves the app exactly as it was. Running it again after a pass changes nothing.
"""

import json
import logging
import re
import subprocess
from pathlib import Path

from pbimig.check_fields import run_check_fields
from pbimig.policy_gates import check_policy
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
MODE_LINE = re.compile(r'^MODE = "[a-z_]+"$', re.MULTILINE)


def step(sid: str, passed: bool, detail: str) -> dict:
    return {"id": sid, "passed": passed, "detail": detail}


def steps_until_switch(folder: Path, run) -> list[dict]:
    layer = folder / "output" / "app" / "data_layer.py"
    if not layer.is_file() or len(MODE_LINE.findall(layer.read_text(encoding="utf-8"))) != 1:
        return [step("app", False, "output/app/data_layer.py with one MODE line not found (run `pbimig build-pages`)")]
    steps = [step("app", True, "generated app found")]
    try:
        mode = load_yaml(folder / "policy.yaml").get("max_data_mode")
    except InputError as exc:
        return steps + [step("data_mode", False, str(exc))]
    if mode != "real":
        return steps + [step("data_mode", False, f"policy max_data_mode is {mode}: real data not allowed")]
    steps.append(step("data_mode", True, "policy allows real data"))
    fields = run_check_fields(folder, run=run)
    if not (fields["passed"] and fields["metadata_source"] == "snowflake"):
        return steps + [step("field_check", False, "; ".join(fields["problems"])[:500] or
                             f"metadata came from {fields['metadata_source']}, not Snowflake")]
    steps.append(step("field_check", True, "every needed column found in Snowflake"))
    gate = check_policy(folder, "cutover")
    failed = [f"{c['id']}: {c['detail']}" for c in gate["checks"] if not c["passed"]]
    return steps + [step("policy", not failed, "; ".join(failed)[:500] or "cutover gate passed")]


def run_cutover(folder: Path, run=subprocess.run) -> dict:
    steps = steps_until_switch(folder, run)
    if all(s["passed"] for s in steps):
        layer = folder / "output" / "app" / "data_layer.py"
        text = layer.read_text(encoding="utf-8")
        layer.write_text(MODE_LINE.sub('MODE = "real"', text), encoding="utf-8", newline="\n")
        steps.append(step("mode", True, 'data_layer.py MODE = "real"'))
    result = {"passed": all(s["passed"] for s in steps), "steps": steps}
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / "cutover.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                                 encoding="utf-8", newline="\n")
    for s in steps:
        (log.info if s["passed"] else log.error)("cutover %-11s %s: %s", s["id"],
                                                 "passed" if s["passed"] else "FAILED", s["detail"])
    return result
