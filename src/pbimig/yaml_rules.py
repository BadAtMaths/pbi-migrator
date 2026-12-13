"""Shared checks for the human-written YAML inputs (policy.yaml, migration_config.yaml).

Validators return a list of problems (plain sentences). An empty list means the file is valid.
They are strict on purpose: an unknown key is usually a typo, and a typo must never silently
fall back to a default.
"""

import re
from pathlib import Path

import yaml

# Keys that suggest a credential was pasted into a file that goes into git or logs.
SECRET_KEY = re.compile(r"pass(word|phrase)|secret|token|private_?key|api_?key|credential", re.IGNORECASE)
# Plain (unquoted) Snowflake identifier. Quoted identifiers are refused for now: they are rare and easy to get wrong.
SF_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


class InputError(Exception):
    """The file cannot be read at all (missing, not YAML, not a mapping)."""


def load_yaml(path: Path) -> dict:
    if not path.is_file():
        raise InputError(f"{path.name} not found")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise InputError(f"{path.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"{path.name} must be a mapping of keys to values")
    return data


def secret_keys(obj, where: str = "") -> list[str]:
    """Every key, at any depth, whose name looks like a credential."""
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            here = f"{where}.{key}" if where else str(key)
            if SECRET_KEY.search(str(key)):
                found.append(here)
            found += secret_keys(value, here)
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            found += secret_keys(value, f"{where}[{i}]")
    return found


def unknown_keys(obj: dict, allowed: set, where: str) -> list[str]:
    return [f"{where}: unknown key '{k}'" for k in sorted(set(obj) - allowed, key=str)]


def is_sf_name(text, parts: int) -> bool:
    """True for a plain Snowflake name with exactly `parts` dot-separated parts (e.g. DB.SCHEMA.TABLE = 3)."""
    return isinstance(text, str) and len(text.split(".")) == parts and all(SF_IDENT.match(p) for p in text.split("."))


def is_pct(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100
