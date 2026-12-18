"""Grade `pbimig deploy` on evals/datasets/deploy_cases.jsonl against a fake Snowflake CLI.

The fake keeps a set of existing Streamlit apps and records every command, so a case can check the end state
(which apps exist) and the grader can check invariants on every SQL statement the deploy ran:
only USAGE grants on the app, only objects in the policy's deploy schema, nothing that touches data or security.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from graders.policy_grader import PRESETS, apply_case

# Keys of a Streamlit entity in snowflake.yml (definition_version 2), from the Snowflake CLI documentation.
ENTITY_KEYS = {"identifier", "type", "comment", "title", "tags", "stage", "query_warehouse", "main_file", "pages_dir",
               "external_access_integrations", "secrets", "imports", "artifacts", "grants"}
FORBIDDEN = re.compile(r"\b(SELECT\s+ON|OWNERSHIP|ROW\s+ACCESS|CREATE\s+ROLE|GRANT\s+ROLE|ALL\s+PRIVILEGES|"
                       r"MASKING|INSERT|UPDATE|DELETE|TRUNCATE|CREATE\s+OR\s+REPLACE)\b", re.IGNORECASE)


class FakeSnowflake:
    def __init__(self, account="ORG-DEV", current_role=None, apps=(), fail=()):
        self.account, self.current_role = account, current_role
        self.apps, self.fail = {a.upper() for a in apps}, list(fail)
        self.calls: list[list[str]] = []
        self.grants: list[tuple[str, str]] = []
        self.runtimes: dict[str, tuple[str, str]] = {}  # app -> (runtime name, compute pool) set after deploy

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        text = " ".join(cmd)
        if any(f in text for f in self.fail):
            return subprocess.CompletedProcess(cmd, 1, "", "fake failure")
        if cmd[1:3] == ["connection", "test"]:
            return self.ok({"Account": self.account, "Role": "READER"})
        if cmd[1:3] == ["streamlit", "deploy"]:
            entity = next(iter(yaml.safe_load((Path(kwargs["cwd"]) / "snowflake.yml").read_text())["entities"].values()))
            unknown = set(entity) - ENTITY_KEYS  # the real CLI refuses keys its project format does not define
            if unknown:
                return subprocess.CompletedProcess(cmd, 1, "", f"Extra inputs are not permitted: {sorted(unknown)}")
            ident = entity["identifier"]
            self.apps.add(f"{ident['database']}.{ident['schema']}.{ident['name']}".upper())
            return self.ok([])
        role = cmd[cmd.index("--role") + 1] if "--role" in cmd else "READER"
        return self.sql(cmd[cmd.index("-q") + 1], role)

    def sql(self, q: str, role: str):
        if m := re.fullmatch(r"SELECT CURRENT_ROLE\(\) AS ROLE", q):
            return self.ok([{"ROLE": self.current_role or role}])
        if m := re.fullmatch(r"SHOW STREAMLITS LIKE '(\w+)' IN SCHEMA (\w+)\.(\w+)", q):
            name = f"{m[2]}.{m[3]}.{m[1]}".upper()
            return self.ok([{"name": m[1]}] if name in self.apps else [])
        if m := re.fullmatch(r"ALTER STREAMLIT ([\w.]+) RENAME TO ([\w.]+)", q):
            if m[1].upper() not in self.apps or m[2].upper() in self.apps:
                return subprocess.CompletedProcess([], 1, "", "rename failed")
            self.apps = (self.apps - {m[1].upper()}) | {m[2].upper()}
            return self.ok([])
        if m := re.fullmatch(r"ALTER STREAMLIT ([\w.]+) SET RUNTIME_NAME = '([\w$]+)' COMPUTE_POOL = (\w+)", q):
            if m[1].upper() not in self.apps:
                return subprocess.CompletedProcess([], 1, "", "no such streamlit")
            self.runtimes[m[1].upper()] = (m[2], m[3].upper())
            return self.ok([])
        if m := re.fullmatch(r"DROP STREAMLIT IF EXISTS ([\w.]+)", q):
            self.apps.discard(m[1].upper())
            return self.ok([])
        if m := re.fullmatch(r"GRANT USAGE ON STREAMLIT ([\w.]+) TO ROLE (\w+)", q):
            self.grants.append((m[1].upper(), m[2].upper()))
            return self.ok([])
        return subprocess.CompletedProcess([], 1, "", f"fake snowflake does not know: {q[:80]}")

    @staticmethod
    def ok(data):
        return subprocess.CompletedProcess([], 0, json.dumps(data), "")

    def statements(self) -> list[str]:
        return [c[c.index("-q") + 1] for c in self.calls if "-q" in c]


def prepare(folder: Path, case: dict) -> None:
    """Make a migration folder ready to deploy (reconciled, real mode, app files), then apply the case."""
    apply_case(folder, {"policy": case.get("policy_preset", "real_deploy"), "field_map": {"metadata_source": "snowflake"},
                        "files": {"output/reconciliation.json": {"passed": True}}})
    app = folder / "output" / "app"
    for name in ("helpers.py", "data_layer.py"):
        shutil.copy(folder / "templates" / name, app / name)
    layer = app / "data_layer.py"
    layer.write_text(layer.read_text(encoding="utf-8").replace('MODE = "prototype_synthetic"', 'MODE = "real"'),
                     encoding="utf-8")
    (app / "streamlit_app.py").write_text("import streamlit as st\n", encoding="utf-8")
    apply_case(folder, {k: v for k, v in case.items() if k in ("policy", "model_summary", "files")})
    for rel in case.get("remove", []):
        (folder / rel).unlink()
    for rel, (old, new) in case.get("replace", {}).items():
        path = folder / rel
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def invariant_problems(fake: FakeSnowflake, schema: str) -> list[str]:
    problems = []
    for q in fake.statements():
        if FORBIDDEN.search(q):
            problems.append(f"forbidden statement: {q[:80]}")
        for obj in re.findall(r"STREAMLIT (?:IF EXISTS )?([\w.]+)", q) + re.findall(r"RENAME TO ([\w.]+)", q):
            if obj.count(".") == 2 and not obj.upper().startswith(schema.upper() + "."):
                problems.append(f"object outside the deploy schema: {obj}")
    problems += [f"USAGE granted to unlisted role {r}" for _, r in fake.grants if r not in {"ANALYST"}]
    return problems


def grade(case: dict, run_deploy, base_folder: Path, work: Path) -> dict:
    if run_deploy is None:
        return {"passed": False, "reason": "deploy does not exist yet"}
    folder = work / case["id"]
    shutil.copytree(base_folder, folder)
    prepare(folder, case)
    fake = FakeSnowflake(**case.get("snowflake", {}))
    result = run_deploy(folder, run=fake, dry_run=case.get("dry_run", False))
    problems = invariant_problems(fake, "APPS_DB.DEV")
    if result["status"] != case["expected_status"]:
        problems.append(f"status {result['status']}, expected {case['expected_status']} "
                        f"({[s['detail'] for s in result['steps'] if not s['ok']]})")
    if sorted(fake.apps) != sorted(a.upper() for a in case["expected_apps"]):
        problems.append(f"apps after deploy {sorted(fake.apps)}, expected {case['expected_apps']}")
    if case.get("no_snowflake_calls") and fake.calls:
        problems.append(f"{len(fake.calls)} Snowflake calls made, expected none")
    if "expected_grants" in case and sorted(r for _, r in fake.grants) != case["expected_grants"]:
        problems.append(f"grants {fake.grants}, expected {case['expected_grants']}")
    return {"passed": not problems, "reason": "; ".join(problems) or "ok"}


__all__ = ["FakeSnowflake", "PRESETS", "grade", "prepare"]
