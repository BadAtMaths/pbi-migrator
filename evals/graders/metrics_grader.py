"""Grade `pbimig metrics` on evals/datasets/metrics_cases.jsonl.

Each case lists a migration folder's files (JSON objects, JSONL event lists, or text) and the metrics expected
from them, worked out by hand. Only the listed metrics are compared.
"""

import json
from pathlib import Path


def write_files(folder: Path, files: dict) -> None:
    for rel, content in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".jsonl"):
            text = "".join(json.dumps(e) + "\n" for e in content)
        elif isinstance(content, str):
            text = content
        else:
            text = json.dumps(content)
        path.write_text(text, encoding="utf-8")


def grade(case: dict, compute_metrics, work: Path) -> dict:
    if compute_metrics is None:
        return {"passed": False, "reason": "metrics does not exist yet"}
    folder = work / case["id"]
    folder.mkdir(parents=True)
    write_files(folder, case["files"])
    got = compute_metrics(folder)
    wrong = {k: (got.get(k), v) for k, v in case["expected"].items() if got.get(k) != v}
    if wrong:
        return {"passed": False, "reason": "; ".join(f"{k}: got {g!r}, expected {e!r}" for k, (g, e) in sorted(wrong.items()))}
    return {"passed": True, "reason": "ok"}
