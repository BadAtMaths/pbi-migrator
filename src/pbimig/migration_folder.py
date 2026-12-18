"""Create migrations/<name>/: the folder one runtime agent works in (see CLAUDE.md "Two roles").

What goes in:
    CLAUDE.md, .claude/          copied from runtime/ (the product; the agent must not edit them)
    templates/                   copied from templates/ (app helpers the agent uses)
    policy.yaml                  the human-written policy
    input/migration_config.yaml  the human-written config
    input/pbip/                  the report definitions, WITHOUT .pbi/ caches (they can hold data rows)
    input/golden/, input/screenshots/   optional
    input/snowflake_columns.csv  optional: INFORMATION_SCHEMA.COLUMNS export, for check-fields without Snowflake access
    parsed/ output/ logs/        empty, the agent writes here
    state.json                   {"status": "not_started"}
    pyproject.toml               makes `uv run pbimig ...` work in the folder, pinned to this repo's code
"""

import json
import re
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# Never copied: Power BI data caches, binaries and anything secret-looking.
IGNORE = shutil.ignore_patterns(".pbi", "*.abf", "*.pbix", ".env", "*.p8", "*.pem", "connections.toml")


class MigrationError(Exception):
    """The folder cannot be created; the message says what to fix."""


def pyproject(name: str, repo: Path) -> str:
    # A path dependency (not editable): the folder runs the repo's current code, rebuilt when it changes
    # (cache-keys in the repo's pyproject.toml).
    return (f'[project]\nname = "migration-{name}"\nversion = "0.0.0"\nrequires-python = ">=3.11"\n'
            f'dependencies = ["pbimig"]\n\n[tool.uv]\npackage = false\n\n'
            f'[tool.uv.sources]\npbimig = {{ path = "{repo.as_posix()}" }}\n')


def check_sources(pbip: Path, golden: Path | None, screenshots: Path | None) -> None:
    if not pbip.is_dir():
        raise MigrationError(f"PBIP folder not found: {pbip}. A screenshot or PBIX is not enough: "
                             "save the report as a Power BI Project (PBIP).")
    if any(pbip.rglob("*.pbix")):
        raise MigrationError(f"{pbip} contains a .pbix file. Save the report as PBIP and pass that folder only.")
    for folder, label in ((golden, "golden"), (screenshots, "screenshots")):
        if folder is not None and not folder.is_dir():
            raise MigrationError(f"{label} folder not found: {folder}")


def create_migration(name: str, pbip: Path, config: Path, policy: Path, root: Path,
                     golden: Path | None = None, screenshots: Path | None = None,
                     snowflake_columns: Path | None = None, repo: Path = REPO) -> Path:
    """Create root/<name>/ and return its path. Refuses to touch an existing folder."""
    if not NAME.match(name):
        raise MigrationError(f"name '{name}' must be lower case letters, digits, '-' or '_' (max 64)")
    for path, label in ((config, "config"), (policy, "policy"), (snowflake_columns, "snowflake columns")):
        if path is not None and not path.is_file():
            raise MigrationError(f"{label} file not found: {path}")
    check_sources(pbip, golden, screenshots)
    folder = root / name
    if folder.exists():
        raise MigrationError(f"{folder} already exists. Never overwritten: pick another name or remove it yourself.")

    folder.mkdir(parents=True)
    shutil.copy(repo / "runtime" / "CLAUDE.md", folder / "CLAUDE.md")
    shutil.copytree(repo / "runtime" / ".claude", folder / ".claude",
                    ignore=shutil.ignore_patterns(".gitkeep", "__pycache__"))
    shutil.copytree(repo / "templates", folder / "templates", ignore=shutil.ignore_patterns("README.md", "__pycache__"))
    shutil.copy(policy, folder / "policy.yaml")
    (folder / "input").mkdir()
    shutil.copy(config, folder / "input" / "migration_config.yaml")
    shutil.copytree(pbip, folder / "input" / "pbip", ignore=IGNORE)
    if golden is not None:
        shutil.copytree(golden, folder / "input" / "golden", ignore=IGNORE)
    if screenshots is not None:
        shutil.copytree(screenshots, folder / "input" / "screenshots", ignore=IGNORE)
    if snowflake_columns is not None:
        shutil.copy(snowflake_columns, folder / "input" / "snowflake_columns.csv")
    for sub in ("parsed", "output", "logs"):
        (folder / sub).mkdir()
    (folder / "state.json").write_text(json.dumps({"status": "not_started"}) + "\n", encoding="utf-8", newline="\n")
    (folder / "pyproject.toml").write_text(pyproject(name, repo), encoding="utf-8", newline="\n")
    (folder / ".python-version").write_text((repo / ".python-version").read_text(encoding="utf-8"),
                                            encoding="utf-8", newline="\n")
    return folder
