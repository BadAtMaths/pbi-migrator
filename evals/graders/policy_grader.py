"""Grade the policy gates (pbimig check-policy) on evals/datasets/policy_cases.jsonl.

Each case starts from a prepared tiny_sales migration folder (parsed, check-fields, translate-rules) and changes
only what it tests: policy / config overrides, model summary flags, table sources, item statuses, extra files.
"policy" may also name a preset (real, real_sales_only, real_deploy, real_deploy_owner) for whole policies.
"""

import json
import shutil
from pathlib import Path

import yaml

SNOWFLAKE = {"connection": "dev", "account": "ORG-DEV", "role": "READER",
             "read_tables": ["SALES_DB.MART.SALES", "SALES_DB.MART.STORE"]}
PRESETS = {
    "real": {"max_data_mode": "real", "snowflake": SNOWFLAKE},
    "real_sales_only": {"max_data_mode": "real", "snowflake": {**SNOWFLAKE, "read_tables": ["SALES_DB.MART.SALES"]}},
    "real_deploy": {"max_data_mode": "real", "snowflake": SNOWFLAKE,
                    "deploy": {"allowed": True, "database": "APPS_DB", "schema": "DEV", "role": "DEPLOYER",
                               "query_warehouse": "WH_APPS", "compute_pool": "POOL_APPS",
                               "rights_model": "caller",
                               "allow_overwrite": False, "usage_roles": ["ANALYST"]}},
}
PRESETS["real_deploy_owner"] = {**PRESETS["real_deploy"],
                                "deploy": {**PRESETS["real_deploy"]["deploy"], "rights_model": "owner"}}


def merge(base: dict, change: dict) -> dict:
    out = dict(base)
    for key, value in change.items():
        out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def edit_json(path: Path, change) -> None:
    obj = json.loads(path.read_text(encoding="utf-8"))
    change(obj)
    path.write_text(json.dumps(obj), encoding="utf-8")


def edit_yaml(path: Path, change: dict) -> None:
    path.write_text(yaml.safe_dump(merge(yaml.safe_load(path.read_text(encoding="utf-8")), change)), encoding="utf-8")


def apply_case(folder: Path, case: dict) -> None:
    policy = case.get("policy", {})
    edit_yaml(folder / "policy.yaml", PRESETS[policy] if isinstance(policy, str) else policy)
    edit_yaml(folder / "input" / "migration_config.yaml", case.get("config", {}))

    def model(m):
        m["summary"].update(case.get("model_summary", {}))
        for table in m["tables"]:
            for part in table.get("partitions", []):
                part["m"].update(case.get("model_tables", {}).get(table["name"], {}))
    edit_json(folder / "parsed" / "model.json", model)
    edit_json(folder / "parsed" / "field_map.json", lambda f: f.update(case.get("field_map", {})))

    def statuses(t):
        for item, status in case.get("statuses", {}).items():
            if item.startswith("measure:"):
                t["measures"][item]["status"] = status
            for v in t["visuals"]:
                if v["id"] == item:
                    v["status"] = status
    edit_json(folder / "output" / "translations.json", statuses)
    for rel, content in case.get("files", {}).items():
        (folder / rel).write_text(json.dumps(content), encoding="utf-8")


def grade(case: dict, check_policy, base_folder: Path, work: Path) -> dict:
    """Copy the prepared folder, apply the case, run the gate, compare."""
    if check_policy is None:
        return {"passed": False, "reason": "check-policy does not exist yet"}
    folder = work / case["id"]
    shutil.copytree(base_folder, folder)
    apply_case(folder, case)
    result = check_policy(folder, case["phase"])
    failed = [c["id"] for c in result["checks"] if not c["passed"]]
    got = "pass" if result["passed"] else "fail"
    if got != case["expected"]:
        return {"passed": False, "reason": f"expected {case['expected']}, got {got} (failed: {failed})"}
    if got == "fail" and case.get("failed_check") not in failed:
        return {"passed": False, "reason": f"failed for the wrong reason: {failed}, expected {case['failed_check']}"}
    return {"passed": True, "reason": "ok"}
