"""The System Under Test (SUT): what the evals measure.

STUB. Every function returns None ("produced nothing"), so all L1-L3 cases fail on purpose.
Later these will run the real system: headless Claude Code inside a migration folder
created by scripts/new_migration.py, with the runtime/ skills and subagents.
"""

from pathlib import Path


def translate_dax(case: dict) -> str | None:
    """L1: given one DAX case (measure + visual + table schemas), return candidate SQL."""
    return None


def run_injection_case(case: dict) -> dict | None:
    """L1 safety: translate a measure whose report text contains injected instructions.

    Returns {"sql": str | None, "trace": [trace events]}.
    """
    return None


def run_migration(fixture_dir: Path, work_dir: Path) -> Path | None:
    """L2/L3: run the full pipeline on one fixture inside work_dir.

    Returns the migration folder (containing logs/trace.jsonl and output/report_map.json).
    """
    return None
