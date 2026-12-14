"""pbimig cutover: graded on evals/datasets/cutover_cases.jsonl, plus the CLI."""

import shutil
from pathlib import Path

import pytest

from graders.cutover_grader import grade
from graders.guard_grader import load_cases
from pbimig import main
from pbimig.check_fields import run_check_fields
from pbimig.cutover import run_cutover
from pbimig.migration_folder import create_migration
from pbimig.parse_pbip import parse
from pbimig.translate_rules import translate_all

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "dev" / "tiny_sales"
CASES = load_cases(ROOT / "evals" / "datasets" / "cutover_cases.jsonl")


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> Path:
    folder = create_migration("base", FIXTURE / "pbip", FIXTURE / "migration_config.yaml", FIXTURE / "policy.yaml",
                              tmp_path_factory.mktemp("m"), golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    parse(folder / "input" / "pbip", folder / "parsed")
    run_check_fields(folder)
    translate_all(folder / "parsed", folder / "output")
    return folder


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_cutover_case(case, base, tmp_path):
    assert grade(case, run_cutover, base, tmp_path)["reason"] == "ok"


def test_refused_cutover_never_queries_snowflake(base, tmp_path):
    folder = Path(shutil.copytree(base, tmp_path / "f"))
    calls = []
    result = run_cutover(folder, run=lambda cmd, **kw: calls.append(cmd))
    assert not result["passed"] and calls == []  # no app yet: stops at the first step


def test_cli(base, tmp_path):
    folder = Path(shutil.copytree(base, tmp_path / "f"))
    assert main(["cutover", "--folder", str(folder)]) == 1
    assert (folder / "logs" / "cutover.json").is_file()
