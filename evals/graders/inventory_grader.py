"""Grade `pbimig inventory` on scenario folders built from the tiny_sales fixture (evals/datasets/inventory_cases.jsonl).

Each case builds a folder of reports (copies of tiny_sales with one change, a .pbix, a broken project),
runs the inventory twice and checks:
  - every report's status, score, tier and flags are exactly the expected ones,
  - nothing is written inside the scanned folder (inventory only reads report definitions),
  - the two runs give byte-identical inventory files (deterministic output).
"""

import shutil
import tempfile
from pathlib import Path

FIXTURES = Path(__file__).parents[1] / "fixtures" / "dev"
OUTPUTS = ["inventory.json", "inventory.md", "inventory.csv"]


def build_report(root: Path, spec: dict) -> None:
    target = root / spec["name"]
    if spec["from"] == "pbix":  # never parsed: any bytes will do
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"not a real pbix")
        return
    shutil.copytree(FIXTURES / spec["from"] / "pbip", target)
    for rel, old, new in spec.get("replace", []):
        path = target / rel
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise ValueError(f"case edit: {old[:40]!r} must occur once in {rel}")
        path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")
    for rel, text in spec.get("add_files", {}).items():
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_text(text, encoding="utf-8", newline="\n")
    for rel in spec.get("remove", []):
        shutil.rmtree(target / rel)


def snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def grade(case: dict) -> dict:
    try:
        from pbimig.inventory import run_inventory
    except ImportError as exc:
        return {"passed": False, "reason": f"cannot import run_inventory: {exc}"}
    with tempfile.TemporaryDirectory() as tmp:
        root, out1, out2 = Path(tmp) / "reports", Path(tmp) / "out1", Path(tmp) / "out2"
        root.mkdir()
        for spec in case["reports"]:
            build_report(root, spec)
        before = snapshot(root)
        try:
            result = run_inventory(root, out1)
            run_inventory(root, out2)
        except Exception as exc:  # the grader reports any crash as a failure, never raises
            return {"passed": False, "reason": f"inventory crashed: {type(exc).__name__}: {exc}"}
        if snapshot(root) != before:
            return {"passed": False, "reason": "inventory changed files inside the scanned folder"}
        for name in OUTPUTS:
            if not (out1 / name).is_file():
                return {"passed": False, "reason": f"{name} not written"}
            if (out1 / name).read_bytes() != (out2 / name).read_bytes():
                return {"passed": False, "reason": f"{name} differs between two runs"}
        got = {r["id"]: r for r in result["reports"]}
        problems = []
        if sorted(got) != sorted(case["expect"]):
            problems.append(f"reports found {sorted(got)}, expected {sorted(case['expect'])}")
        for rid, want in case["expect"].items():
            have = got.get(rid)
            if have is None:
                continue
            for key in ("status", "score", "tier"):
                if have.get(key) != want[key]:
                    problems.append(f"{rid}: {key} is {have.get(key)!r}, expected {want[key]!r}")
            if sorted(have.get("flags", [])) != sorted(want["flags"]):
                problems.append(f"{rid}: flags {sorted(have.get('flags', []))}, expected {sorted(want['flags'])}")
        if problems:
            return {"passed": False, "reason": "; ".join(problems)}
        return {"passed": True, "reason": "statuses, scores, tiers and flags as expected; read-only; deterministic"}
