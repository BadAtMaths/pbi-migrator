"""Migration folder creation (scripts/new_migration.py) and the phase-0 preflight."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from pbimig import main
from pbimig.migration_config import validate_config
from pbimig.migration_folder import MigrationError, create_migration
from pbimig.policy import validate_policy
from pbimig.preflight import check_snowflake, run_preflight

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
EXAMPLE_POLICY = yaml.safe_load((ROOT / "runtime" / "policy.example.yaml").read_text(encoding="utf-8"))
EXAMPLE_CONFIG = yaml.safe_load((ROOT / "runtime" / "migration_config.example.yaml").read_text(encoding="utf-8"))
REAL = {**EXAMPLE_POLICY, "max_data_mode": "real"}


def new_folder(tmp_path, name="tiny", **kwargs) -> Path:
    kwargs.setdefault("golden", FIXTURE / "golden")  # the fixture config lists golden files
    return create_migration(name, FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                            tmp_path / "migrations", **kwargs)


# --- policy.yaml and migration_config.yaml ---------------------------------------------------------

def test_examples_and_fixture_files_are_valid():
    assert validate_policy(EXAMPLE_POLICY) == []
    assert validate_policy(REAL) == []
    assert validate_config(EXAMPLE_CONFIG) == []
    assert validate_policy(yaml.safe_load((FIXTURE / "policy.yaml").read_text(encoding="utf-8"))) == []
    assert validate_config(yaml.safe_load((FIXTURE / "migration_config.yaml").read_text(encoding="utf-8"))) == []


@pytest.mark.parametrize("change, expected", [
    ({"snowflake": {**EXAMPLE_POLICY["snowflake"], "private_key_passphrase": "x"}}, "looks like a credential"),
    ({"max_data_modes": "real"}, "unknown key 'max_data_modes'"),                         # a typo is an error
    ({"max_data_mode": "everything"}, "max_data_mode must be one of"),
    ({"min_parse_coverage_pct": 150}, "min_parse_coverage_pct"),
    ({"max_data_mode": "real", "snowflake": None}, "snowflake section is required"),
    ({"deploy": {**EXAMPLE_POLICY["deploy"], "allowed": True}}, "requires max_data_mode: real"),
    ({"max_data_mode": "real", "deploy": {"allowed": True, "rights_model": "admin"}}, "rights_model"),
    ({"snowflake": {**EXAMPLE_POLICY["snowflake"], "read_tables": ["SALES"]}}, "DATABASE.SCHEMA.TABLE"),
])
def test_policy_problems(change, expected):
    problems = validate_policy({**EXAMPLE_POLICY, **change})
    assert any(expected in p for p in problems), problems


@pytest.mark.parametrize("change, expected", [
    ({"golden": [{"file": "../secret.csv", "visual": "visual:bar01"}]}, "no folders"),
    ({"golden": [{"file": "a.csv", "visual": "bar01"}]}, "visual id"),
    ({"critical_kpis": ["Total Sales"]}, "critical_kpis"),
    ({"scope": {"pages": []}}, "scope.pages"),
    ({"source_mapping": {"table:targets": "TARGETS"}}, "source_mapping"),
    ({"app_name": "my app"}, "app_name"),
    ({"api_token": "x"}, "looks like a credential"),
])
def test_config_problems(change, expected):
    problems = validate_config({**EXAMPLE_CONFIG, **change})
    assert any(expected in p for p in problems), problems


# --- creating the folder ---------------------------------------------------------------------------

def test_create_migration_layout(tmp_path):
    folder = new_folder(tmp_path)
    for rel in ("CLAUDE.md", ".claude/settings.json", "templates/helpers.py", "templates/data_layer.py",
                "policy.yaml", "input/migration_config.yaml", "state.json", "pyproject.toml", ".python-version"):
        assert (folder / rel).is_file(), rel
    for rel in ("parsed", "output", "logs", "input/pbip/TinySales.Report"):
        assert (folder / rel).is_dir(), rel
    assert (folder / "CLAUDE.md").read_text(encoding="utf-8").startswith("# CLAUDE.md (RUNTIME)")
    assert not list(folder.rglob(".gitkeep")) and not (folder / "templates" / "README.md").exists()
    assert json.loads((folder / "state.json").read_text(encoding="utf-8")) == {"status": "not_started"}
    assert f'path = "{ROOT.as_posix()}"' in (folder / "pyproject.toml").read_text(encoding="utf-8")


def test_data_caches_are_never_copied(tmp_path):
    pbip = tmp_path / "src"
    import shutil
    shutil.copytree(FIXTURE / "pbip", pbip)
    (pbip / "TinySales.SemanticModel" / ".pbi").mkdir()
    (pbip / "TinySales.SemanticModel" / ".pbi" / "cache.abf").write_bytes(b"rows")
    folder = create_migration("tiny", pbip, FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path / "migrations")
    assert not list(folder.rglob(".pbi")) and not list(folder.rglob("*.abf"))


def test_create_migration_refusals(tmp_path):
    with pytest.raises(MigrationError, match="lower case"):
        new_folder(tmp_path, name="My Report")
    with pytest.raises(MigrationError, match="PBIP folder not found"):
        create_migration("x", tmp_path / "none", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml", tmp_path)
    pbix_dir = tmp_path / "pbix"
    pbix_dir.mkdir()
    (pbix_dir / "report.pbix").write_bytes(b"")
    with pytest.raises(MigrationError, match=r"\.pbix"):
        create_migration("x", pbix_dir, FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml", tmp_path)
    new_folder(tmp_path)
    with pytest.raises(MigrationError, match="already exists"):  # never overwritten
        new_folder(tmp_path)


# --- preflight -------------------------------------------------------------------------------------

def test_preflight_passes_on_a_new_folder_and_is_deterministic(tmp_path):
    folder = new_folder(tmp_path)
    result = run_preflight(folder)
    assert result["passed"], result
    assert [c["id"] for c in result["checks"]] == ["layout", "pbip", "policy", "config", "golden", "snowflake"]
    assert "skipped" in result["checks"][-1]["detail"]  # synthetic mode: Snowflake is never contacted
    first = (folder / "logs" / "preflight.json").read_bytes()
    run_preflight(folder)
    assert (folder / "logs" / "preflight.json").read_bytes() == first and b"\r\n" not in first


def failed(result: dict) -> dict:
    return {c["id"]: c["detail"] for c in result["checks"] if not c["passed"]}


def test_preflight_failures(tmp_path):
    folder = new_folder(tmp_path)
    (folder / "input" / "pbip" / "TinySales.SemanticModel" / ".pbi").mkdir()     # cache slipped in
    config = yaml.safe_load((folder / "input" / "migration_config.yaml").read_text(encoding="utf-8"))
    config["golden"] = [{"file": "missing_export.csv", "visual": "visual:bar01"}]  # listed, not present
    (folder / "input" / "migration_config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (folder / "policy.yaml").write_text("policy_version: 1\nmax_data_mode: [", encoding="utf-8")
    problems = failed(run_preflight(folder))
    assert ".pbi/ data cache" in problems["pbip"]
    assert "not valid YAML" in problems["policy"]
    assert "skipped" in problems["golden"] and "skipped" in problems["snowflake"]
    (folder / "policy.yaml").write_text(yaml.safe_dump(EXAMPLE_POLICY), encoding="utf-8")
    assert "missing_export.csv" in failed(run_preflight(folder))["golden"]


def test_preflight_needs_a_folder_made_by_the_script(tmp_path):
    problems = failed(run_preflight(tmp_path))
    assert "new_migration.py" in problems["layout"] and "PBIP folder not found" in problems["pbip"]


def fake_snow(stdout="", returncode=0, timeout=False):
    def run(cmd, **kwargs):
        assert cmd[:3] == ["snow", "connection", "test"] and kwargs["timeout"] > 0
        if timeout:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="auth failed")
    return run


def test_snowflake_check_in_real_mode():
    ok = json.dumps({"Connection name": "pbimig_dev", "Status": "OK", "Account": "myorg-dev", "Role": "PBIMIG_READER"})
    assert check_snowflake(REAL, fake_snow(ok))["passed"]
    rows = json.dumps([{"key": "Account", "value": "MYORG-DEV"}, {"key": "Role", "value": "PBIMIG_READER"}])
    assert check_snowflake(REAL, fake_snow(rows))["passed"]
    wrong = json.dumps({"Account": "MYORG-PROD", "Role": "PBIMIG_READER"})
    assert "MYORG-PROD" in check_snowflake(REAL, fake_snow(wrong))["detail"]          # wrong account: stop
    assert "auth failed" in check_snowflake(REAL, fake_snow(returncode=1))["detail"]
    assert "key-pair" in check_snowflake(REAL, fake_snow(timeout=True))["detail"]      # never hang unattended


def test_cli_and_script(tmp_path):
    folder = new_folder(tmp_path)
    assert main(["preflight", "--folder", str(folder)]) == 0
    assert main(["preflight", "--folder", str(tmp_path)]) == 1
    spec = importlib.util.spec_from_file_location("new_migration", ROOT / "scripts" / "new_migration.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    args = ["--pbip", str(FIXTURE / "pbip"), "--config", str(FIXTURE / "migration_config.yaml"),
            "--policy", str(FIXTURE / "policy.yaml"), "--golden", str(FIXTURE / "golden"), "--root", str(tmp_path / "m")]
    assert script.main(["--name", "tiny"] + args) == 0
    assert script.main(["--name", "tiny"] + args) == 2  # exists: not created again
