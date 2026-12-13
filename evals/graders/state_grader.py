"""Grade state/resume (pbimig state) on evals/datasets/state_cases.jsonl.

Each case starts from a prepared tiny_sales folder (parse, check-fields, translate-rules done), optionally changes
the policy, then runs steps in order. A step can first write or delete files, then calls start / done / escalate
and checks the result: ok, next_phase, run status, must_escalate.
"""

import json
import shutil
from pathlib import Path

from graders.policy_grader import PRESETS, edit_yaml


def apply_files(folder: Path, files: dict, remove: list) -> None:
    """Write/delete files. "$RUN_ID" in a text file becomes the run's id (only known once the run started)."""
    state = folder / "state.json"
    run_id = json.loads(state.read_text(encoding="utf-8")).get("run_id", "") if state.is_file() else ""
    for rel, content in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content.replace("$RUN_ID", run_id) if isinstance(content, str) else json.dumps(content)
        path.write_text(text, encoding="utf-8")
    for rel in remove:
        (folder / rel).unlink(missing_ok=True)


def grade(case: dict, state_api, base_folder: Path, work: Path) -> dict:
    if state_api is None:
        return {"passed": False, "reason": "state does not exist yet"}
    folder = work / case["id"]
    shutil.copytree(base_folder, folder)
    if "policy" in case:
        edit_yaml(folder / "policy.yaml", PRESETS[case["policy"]] if isinstance(case["policy"], str) else case["policy"])
    for n, step in enumerate(case["steps"], start=1):
        apply_files(folder, step.get("files", {}), step.get("remove", []))
        if "state" in step:  # simulate a crash / a hand edit of state.json
            (folder / "state.json").write_text(json.dumps(step["state"]), encoding="utf-8")
        op = step["op"]
        if op == "start":
            got = state_api.start(folder)
        else:
            got = getattr(state_api, op)(folder, step["phase"])
        wrong = {k: (got.get(k), v) for k, v in step["expect"].items() if got.get(k) != v}
        if wrong:
            detail = "; ".join(f"{k}: got {g!r}, expected {e!r}" for k, (g, e) in sorted(wrong.items()))
            return {"passed": False, "reason": f"step {n} ({op} {step.get('phase', '')}): {detail} [{got.get('detail')}]"}
    return {"passed": True, "reason": "ok"}
