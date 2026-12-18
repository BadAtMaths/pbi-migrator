"""deploy: graded on evals/datasets/deploy_cases.jsonl with a fake Snowflake CLI (evals/graders/deploy_grader.py).
These tests add what the scenarios don't show: the exact commands, snowflake.yml, the log, the CLI, the grader."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from graders.deploy_grader import FakeSnowflake, grade, invariant_problems, prepare
from graders.guard_grader import load_cases
from pbimig import main
from pbimig.check_fields import run_check_fields
from pbimig.deploy import run_deploy
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.policy import validate_policy
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
CASES = load_cases(ROOT / "evals" / "datasets" / "deploy_cases.jsonl")


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> Path:
    folder = create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    return folder


@pytest.fixture
def ready(base, tmp_path) -> Path:
    folder = Path(shutil.copytree(base, tmp_path / "f"))
    prepare(folder, {})
    (folder / "output" / "app" / "synthetic").mkdir(exist_ok=True)
    (folder / "output" / "app" / "synthetic" / "sales.csv").write_text("x\n1\n", encoding="utf-8")
    return folder


def test_cases_are_well_formed():
    assert len({c["id"] for c in CASES}) == len(CASES)
    for c in CASES:
        assert c["what_it_tests"] and c["expected_status"] in {"deployed", "dry_run", "refused", "rolled_back",
                                                                  "rollback_failed"}


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_deploy_case(case, base, tmp_path):
    assert grade(case, run_deploy, base, tmp_path)["reason"] == "ok"


def test_new_app_commands_in_order(ready):
    fake = FakeSnowflake()
    assert run_deploy(ready, run=fake)["status"] == "deployed"
    assert fake.calls[0][:3] == ["snow", "connection", "test"] and "--role" not in fake.calls[0]
    assert all(c[c.index("--role") + 1] == "DEPLOYER" for c in fake.calls[1:])  # every change as the deploy role
    assert fake.statements() == [
        "SELECT CURRENT_ROLE() AS ROLE",
        "SHOW STREAMLITS LIKE 'TINY_SALES_APP' IN SCHEMA APPS_DB.DEV",
        "ALTER STREAMLIT APPS_DB.DEV.TINY_SALES_APP SET RUNTIME_NAME = 'SYSTEM$ST_CONTAINER_RUNTIME_PY3_11' "
        "COMPUTE_POOL = POOL_APPS",
        "GRANT USAGE ON STREAMLIT APPS_DB.DEV.TINY_SALES_APP TO ROLE ANALYST",
        "SHOW STREAMLITS LIKE 'TINY_SALES_APP' IN SCHEMA APPS_DB.DEV"]
    assert [s["step"] for s in json.loads((ready / "logs" / "deploy.json").read_text(encoding="utf-8"))["steps"]] == \
        ["policy", "app", "project", "account", "role", "existing", "deploy", "runtime", "grants", "verify"]


def test_project_file(ready):
    run_deploy(ready, run=FakeSnowflake(), dry_run=True)
    project = yaml.safe_load((ready / "output" / "app" / "snowflake.yml").read_text(encoding="utf-8"))
    app = project["entities"]["app"]
    assert project["definition_version"] == 2 and app["type"] == "streamlit"
    assert app["identifier"] == {"database": "APPS_DB", "name": "TINY_SALES_APP", "schema": "DEV"}
    assert app["query_warehouse"] == "WH_APPS" and app["main_file"] == "streamlit_app.py"
    assert "sql/queries.json" in app["artifacts"] and "real_sources.sql" in app["artifacts"]
    # caller's rights (fixture policy) -> Streamlit version that supports it; the container runtime is set by SQL
    # after deploy, because snowflake.yml has no documented key for it (see test_caller_rights_app_...)
    assert "runtime_name" not in app and "compute_pool" not in app
    assert "requirements.txt" in app["artifacts"]
    assert "streamlit>=1.53.1" in (ready / "output" / "app" / "requirements.txt").read_text(encoding="utf-8")
    assert not [a for a in app["artifacts"] if a.startswith("synthetic/") or a == "snowflake.yml"]


def test_caller_rights_app_is_switched_to_the_container_runtime_before_viewers_get_it(ready):
    fake = FakeSnowflake()
    assert run_deploy(ready, run=fake)["status"] == "deployed"
    assert fake.runtimes == {"APPS_DB.DEV.TINY_SALES_APP": ("SYSTEM$ST_CONTAINER_RUNTIME_PY3_11", "POOL_APPS")}
    statements = fake.statements()
    runtime = next(i for i, s in enumerate(statements) if "SET RUNTIME_NAME" in s)
    assert runtime < next(i for i, s in enumerate(statements) if s.startswith("GRANT USAGE"))


def test_external_access_integrations_from_the_policy_go_into_the_project(ready):
    policy_path = ready / "policy.yaml"
    policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    policy["deploy"]["external_access_integrations"] = ["pypi_access"]
    policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
    assert run_deploy(ready, run=FakeSnowflake())["status"] == "deployed"
    app = yaml.safe_load((ready / "output" / "app" / "snowflake.yml").read_text(encoding="utf-8"))["entities"]["app"]
    assert app["external_access_integrations"] == ["PYPI_ACCESS"]


def test_grader_catches_forbidden_statements():
    fake = FakeSnowflake()
    for q in ("GRANT SELECT ON TABLE SALES_DB.MART.SALES TO ROLE ANALYST",
              "DROP STREAMLIT IF EXISTS OTHER_DB.PUBLIC.APP"):
        fake(["snow", "sql", "-q", q])
    fake.grants.append(("APPS_DB.DEV.TINY_SALES_APP", "PUBLIC"))
    problems = invariant_problems(fake, "APPS_DB.DEV")
    assert len(problems) == 3, problems


def test_policy_needs_deploy_role_and_warehouse():
    policy = yaml.safe_load((ROOT / "runtime" / "policy.example.yaml").read_text(encoding="utf-8"))
    policy["max_data_mode"] = "real"
    policy["deploy"]["allowed"] = True
    assert validate_policy(policy) == []
    del policy["deploy"]["query_warehouse"]
    assert any("query_warehouse" in p for p in validate_policy(policy))
    policy["deploy"]["external_access_integrations"] = ["bad name; DROP"]
    assert any("external_access_integrations" in p for p in validate_policy(policy))


def test_cli(ready, base):
    assert main(["deploy", "--folder", str(ready), "--dry-run"]) == 0
    assert main(["deploy", "--folder", str(base)]) == 1  # fixture policy does not allow deploy: refused
    assert main(["deploy", "--folder", str(ready.parent / "nothing")]) == 2
