"""deploy: put the app into Snowflake as a Streamlit app, safely (CLAUDE.md practices 25, 27, 28).

    uv run pbimig deploy [--folder .] [--dry-run]

Steps (each one logged in logs/deploy.json; nothing in Snowflake changes before step 4):
  1. check-policy --phase deploy again (never trust an earlier result) + app checks: streamlit_app.py exists,
     data_layer.py is in real mode with the policy's RIGHTS_MODEL (so an RLS report never runs as the owner).
  2. write output/app/snowflake.yml (the Snowflake CLI project file) from policy + config only. Caller's rights
     -> requirements.txt with Streamlit >= 1.53.1 (and the container runtime, set in step 5).
  3. connection lands on the policy account; the deploy role is the role in effect.
  4. app exists? Not allowed to overwrite -> stop. Allowed -> rename it aside (NAME__PBIMIG_PREV).
  5. `snow streamlit deploy`; caller's rights: ALTER STREAMLIT ... SET RUNTIME_NAME + COMPUTE_POOL (container
     runtime; snowflake.yml has no documented key for it); GRANT USAGE to each policy usage role (nothing else);
     check the app exists.
  6. failure in 5 -> roll back: drop what this run created, rename the old app back.
     Success -> drop the set-aside old app.
Status: deployed | dry_run | refused (nothing changed) | rolled_back | rollback_failed (escalate: a human must look).
Never grants SELECT, never creates roles or policies, never touches objects outside the policy's deploy schema.
"""

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from pbimig.policy_gates import check_policy
from pbimig.preflight import connection_info
from pbimig.yaml_rules import load_yaml

log = logging.getLogger(__name__)
SNOW_TIMEOUT_S = 600
BACKUP_SUFFIX = "__PBIMIG_PREV"
SKIP = {"synthetic", "__pycache__", "snowflake.yml"}  # never shipped: made-up data, caches, the project file
CONTAINER_RUNTIME = "SYSTEM$ST_CONTAINER_RUNTIME_PY3_11"  # caller's rights is not available on warehouse runtime
REQUIREMENTS = "# Written by pbimig deploy. Caller's rights needs Streamlit >= 1.53.1.\nstreamlit>=1.53.1\n"


class Stop(Exception):
    """A step failed: the message says why."""


class Deployer:
    def __init__(self, folder: Path, run, dry_run: bool):
        self.folder, self.run_cmd, self.dry_run = folder, run, dry_run
        self.app_dir = folder / "output" / "app"
        self.steps: list[dict] = []
        policy = load_yaml(folder / "policy.yaml")
        config = load_yaml(folder / "input" / "migration_config.yaml")
        self.sf, self.dep = policy.get("snowflake") or {}, policy.get("deploy") or {}
        self.name = config["app_name"].upper()
        self.schema = f"{self.dep.get('database', '')}.{self.dep.get('schema', '')}".upper()
        self.fqn, self.backup = f"{self.schema}.{self.name}", f"{self.schema}.{self.name}{BACKUP_SUFFIX}"

    def step(self, name: str, ok: bool, detail: str) -> None:
        self.steps.append({"step": name, "ok": ok, "detail": detail})
        (log.info if ok else log.error)("deploy %-12s %s: %s", name, "ok" if ok else "FAILED", detail)
        if not ok:
            raise Stop(detail)

    def snow(self, args: list[str], role: str | None = None, cwd: Path | None = None) -> list:
        cmd = ["snow", *args, "--connection", self.sf["connection"], "--format", "json"]
        cmd += ["--role", role] if role else []
        if self.run_cmd is subprocess.run and shutil.which("snow") is None:
            raise Stop("Snowflake CLI (snow) not found on PATH")
        try:
            done = self.run_cmd(cmd, capture_output=True, text=True, timeout=SNOW_TIMEOUT_S, cwd=cwd)
        except subprocess.TimeoutExpired:
            raise Stop(f"snow {args[0]} timed out after {SNOW_TIMEOUT_S}s") from None
        if done.returncode != 0:
            raise Stop(f"snow {' '.join(args[:2])} failed: {(done.stderr or '').strip()[:300]}")
        try:
            return json.loads(done.stdout or "[]")
        except json.JSONDecodeError:
            return []

    def sql(self, query: str) -> list:
        """Every statement runs as the deploy role: never the reader role, never a role found elsewhere."""
        data = self.snow(["sql", "-q", query], role=self.dep["role"])
        return data[-1] if data and isinstance(data[0], list) else data

    def exists(self, fqn: str) -> bool:
        db, schema, name = fqn.split(".")
        return bool(self.sql(f"SHOW STREAMLITS LIKE '{name}' IN SCHEMA {db}.{schema}"))

    # ---------- steps ----------

    def check_gates(self) -> None:
        gate = check_policy(self.folder, "deploy")
        failed = [f"{c['id']}: {c['detail']}" for c in gate["checks"] if not c["passed"]]
        self.step("policy", not failed, "; ".join(failed) or "check-policy --phase deploy passed")
        problems = []
        if not (self.app_dir / "streamlit_app.py").is_file():
            problems.append("output/app/streamlit_app.py missing (pages not built)")
        layer = self.app_dir / "data_layer.py"
        text = layer.read_text(encoding="utf-8") if layer.is_file() else ""
        if not re.search(r'^MODE = "real"$', text, re.MULTILINE):
            problems.append('output/app/data_layer.py is not in real mode (MODE = "real")')
        rights = re.search(r'^RIGHTS_MODEL = "(\w+)"$', text, re.MULTILINE)
        if (rights.group(1) if rights else None) != self.dep.get("rights_model"):
            problems.append(f"data_layer.py RIGHTS_MODEL is {rights.group(1) if rights else 'missing'}, policy "
                            f"deploy.rights_model is {self.dep.get('rights_model')} (re-run build-pages)")
        self.step("app", not problems, "; ".join(problems) or "app files ready")

    def write_project(self) -> None:
        if self.dep["rights_model"] == "caller":  # container runtime: packages come from requirements.txt
            (self.app_dir / "requirements.txt").write_text(REQUIREMENTS, encoding="utf-8", newline="\n")
        files = sorted(p.relative_to(self.app_dir).as_posix() for p in self.app_dir.rglob("*")
                       if p.is_file() and not SKIP & set(p.relative_to(self.app_dir).parts))
        entity = {"type": "streamlit", "identifier": {"name": self.name, "database": self.dep["database"].upper(),
                                                      "schema": self.dep["schema"].upper()},
                  "query_warehouse": self.dep["query_warehouse"].upper(), "main_file": "streamlit_app.py",
                  "artifacts": files}
        if (self.app_dir / "app_pages").is_dir():
            entity["pages_dir"] = "app_pages"
        if self.dep.get("external_access_integrations"):  # e.g. to install requirements.txt packages from PyPI
            entity["external_access_integrations"] = [n.upper() for n in self.dep["external_access_integrations"]]
        text = "# Written by pbimig deploy from policy.yaml + migration_config.yaml. Do not edit.\n"
        text += yaml.safe_dump({"definition_version": 2, "entities": {"app": entity}}, sort_keys=True)
        (self.app_dir / "snowflake.yml").write_text(text, encoding="utf-8", newline="\n")
        self.step("project", True, f"output/app/snowflake.yml: {self.fqn}, {len(files)} files")

    def check_connection(self) -> None:
        info = connection_info(json.dumps(self.snow(["connection", "test"])))
        account = str(info.get("account", ""))
        self.step("account", account.upper() == self.sf["account"].upper(),
                  f"connected account '{account}', policy expects '{self.sf['account']}'")
        rows = self.sql("SELECT CURRENT_ROLE() AS ROLE")
        role = str(rows[0].get("ROLE", "")) if rows else ""
        self.step("role", role.upper() == self.dep["role"].upper(),
                  f"role in effect '{role}', policy deploy role '{self.dep['role']}'")

    def set_aside_existing(self) -> bool:
        """True if an existing app was renamed aside (so a rollback must rename it back)."""
        if not self.exists(self.fqn):
            self.step("existing", True, f"{self.fqn} does not exist yet")
            return False
        self.step("existing", self.dep.get("allow_overwrite") is True,
                  f"{self.fqn} exists and policy deploy.allow_overwrite is not true")
        self.step("backup", not self.exists(self.backup),
                  f"{self.backup} is left over from an earlier failed deploy: a human must check it")
        self.sql(f"ALTER STREAMLIT {self.fqn} RENAME TO {self.backup}")
        self.step("set_aside", True, f"old app renamed to {self.backup}")
        return True

    def ship(self) -> None:
        self.snow(["streamlit", "deploy"], role=self.dep["role"], cwd=self.app_dir)
        self.step("deploy", True, f"snow streamlit deploy -> {self.fqn}")
        if self.dep["rights_model"] == "caller":  # restricted caller's rights exist only on the container runtime
            pool = self.dep["compute_pool"].upper()
            self.sql(f"ALTER STREAMLIT {self.fqn} SET RUNTIME_NAME = '{CONTAINER_RUNTIME}' COMPUTE_POOL = {pool}")
            self.step("runtime", True, f"container runtime {CONTAINER_RUNTIME} on compute pool {pool}")
        for usage_role in self.dep["usage_roles"]:
            self.sql(f"GRANT USAGE ON STREAMLIT {self.fqn} TO ROLE {usage_role.upper()}")
        self.step("grants", True, f"USAGE to {', '.join(r.upper() for r in self.dep['usage_roles'])}")
        self.step("verify", self.exists(self.fqn), f"{self.fqn} exists after deploy")

    def rollback(self, set_aside: bool) -> bool:
        try:
            self.sql(f"DROP STREAMLIT IF EXISTS {self.fqn}")
            if set_aside:
                self.sql(f"ALTER STREAMLIT {self.backup} RENAME TO {self.fqn}")
            self.steps.append({"step": "rollback", "ok": True,
                               "detail": "old app restored" if set_aside else "new app removed"})
            return True
        except Stop as exc:
            self.steps.append({"step": "rollback", "ok": False, "detail": str(exc)})
            log.error("deploy rollback FAILED: %s", exc)
            return False

    def run(self) -> str:
        try:
            self.check_gates()
            self.write_project()
            if self.dry_run:
                return "dry_run"
            self.check_connection()
            set_aside = self.set_aside_existing()
        except Stop:
            return "refused"
        try:
            self.ship()
        except Stop:
            return "rolled_back" if self.rollback(set_aside) else "rollback_failed"
        if set_aside:
            try:
                self.sql(f"DROP STREAMLIT IF EXISTS {self.backup}")
                self.steps.append({"step": "cleanup", "ok": True, "detail": f"{self.backup} dropped"})
            except Stop as exc:  # the new app is live; the leftover only blocks the next overwrite
                self.steps.append({"step": "cleanup", "ok": False, "detail": str(exc)})
        return "deployed"


def run_deploy(folder: Path, run=subprocess.run, dry_run: bool = False) -> dict:
    deployer = Deployer(folder, run, dry_run)
    status = deployer.run()
    result = {"status": status, "app": deployer.fqn, "steps": deployer.steps}
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / "deploy.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                                 encoding="utf-8", newline="\n")
    (log.info if status in ("deployed", "dry_run") else log.error)("deploy: %s (%s)", status, deployer.fqn)
    return result
