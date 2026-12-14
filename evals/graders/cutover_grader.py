"""Grade `pbimig cutover` on evals/datasets/cutover_cases.jsonl.

Each case copies the prepared tiny_sales folder, builds the synthetic app (synth-data, build-pages), applies the
case (policy preset, statuses, model flags: policy_grader.apply_case), then runs cutover against a fake Snowflake
that answers the metadata query from the fixture's snowflake_columns.csv (minus dropped columns, or failing).

Pass = the right outcome for the right reason, MODE is "real" only after a passed cutover, and nothing else in
the app changed (cutover swaps the data layer only: practice 8).
"""

import csv
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from graders.policy_grader import apply_case

FIXTURE_COLUMNS = Path(__file__).parents[1] / "fixtures" / "dev" / "tiny_sales" / "snowflake_columns.csv"
MODE_LINE = re.compile(r'^MODE = "([a-z_]+)"$', re.MULTILINE)
SWAPPED = {"data_layer.py", "real_sources.sql"}  # the only app files cutover may change


def fake_snow(drop: list[str], fail: bool):
    """A stand-in for `snow sql`: returns the fixture's INFORMATION_SCHEMA rows (TABLE.COLUMN in drop removed)."""
    with FIXTURE_COLUMNS.open(encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if f"{r['TABLE_NAME']}.{r['COLUMN_NAME']}" not in drop]

    def run(cmd, **_kw):
        if fail:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="could not connect")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(rows), stderr="")
    return run


def app_snapshot(app: Path) -> dict:
    return {str(p.relative_to(app)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(app.rglob("*")) if p.is_file() and p.name not in SWAPPED and "__pycache__" not in p.parts}


def mode_of(folder: Path) -> str | None:
    layer = folder / "output" / "app" / "data_layer.py"
    match = MODE_LINE.search(layer.read_text(encoding="utf-8")) if layer.is_file() else None
    return match.group(1) if match else None


def grade(case: dict, run_cutover, base_folder: Path, work: Path) -> dict:
    if run_cutover is None:
        return {"passed": False, "reason": "cutover does not exist yet"}
    from pbimig.build_pages import build_pages
    from pbimig.synth_data import synth_all

    folder = work / case["id"]
    shutil.copytree(base_folder, folder)
    if case.get("app", True):
        synth_all(folder / "parsed", folder / "output" / "app" / "synthetic")
        build_pages(folder)
    apply_case(folder, case)
    app = folder / "output" / "app"
    before_files, before_mode = app_snapshot(app), mode_of(folder)
    layer = app / "data_layer.py"
    before_layer = layer.read_text(encoding="utf-8").splitlines() if layer.is_file() else None

    run = fake_snow(case.get("drop_columns", []), case.get("snowflake_fails", False))
    result = run_cutover(folder, run=run)
    if case.get("twice"):
        result = run_cutover(folder, run=run)

    problems = []
    got = "pass" if result["passed"] else "fail"
    failed = [s["id"] for s in result.get("steps", []) if not s["passed"]]
    if got != case["expected"]:
        problems.append(f"expected {case['expected']}, got {got} (failed steps: {failed})")
    elif got == "fail" and case.get("failed_step") not in failed:
        problems.append(f"failed for the wrong reason: {failed}, expected {case['failed_step']}")
    want_mode = "real" if case["expected"] == "pass" else before_mode
    if mode_of(folder) != want_mode:
        problems.append(f"MODE is {mode_of(folder)!r}, expected {want_mode!r}")
    if app_snapshot(app) != before_files:
        problems.append("cutover changed app files other than the data layer")
    if before_layer is not None:
        after = layer.read_text(encoding="utf-8").splitlines()
        changed = [a for a, b in zip(before_layer, after) if a != b]
        if len(after) != len(before_layer) or any(not line.startswith("MODE = ") for line in changed):
            problems.append("data_layer.py changed beyond its MODE line")
    if not (folder / "logs" / "cutover.json").is_file():
        problems.append("logs/cutover.json not written")
    return {"passed": not problems, "reason": "; ".join(problems) or "ok"}
