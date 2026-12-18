"""A migration folder installs only the normal dependencies: everything src/pbimig imports must be one of them."""

import ast
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE_OF = {"yaml": "pyyaml"}  # import name -> package name, where they differ


def imported_packages() -> set[str]:
    names = set()
    for path in (REPO / "src" / "pbimig").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):  # also imports inside functions
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names.add(node.module.split(".")[0])
    return {PACKAGE_OF.get(n, n) for n in names - set(sys.stdlib_module_names) - {"pbimig"}}


def test_everything_the_tool_imports_is_a_normal_dependency():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {d.split(">")[0].split("=")[0].strip() for d in project["dependencies"]}
    assert imported_packages() == declared  # both ways: nothing missing, nothing unused


def test_migration_folders_rebuild_the_tool_when_its_code_changes():
    keys = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["uv"]["cache-keys"]
    assert {"file": "src/**/*.py"} in keys and {"file": "src/**/*.yaml"} in keys  # dax_rules/blocked.yaml
