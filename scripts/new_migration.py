"""Create migrations/<name>/ from runtime/ plus the report inputs, then run the preflight.

    uv run scripts/new_migration.py --name sales-overview --pbip <PBIP folder> \
        --config <migration_config.yaml> --policy <policy.yaml> [--golden <folder>] [--screenshots <folder>]

Then run the runtime agent inside the new folder (interactive `claude`, or headless through evals/run_evals.py).
Exit codes: 0 created and preflight passed, 1 created but preflight failed, 2 not created.
"""

import argparse
import logging
import sys
from pathlib import Path

from pbimig.migration_folder import REPO, MigrationError, create_migration
from pbimig.preflight import run_preflight

log = logging.getLogger("new_migration")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True)
    parser.add_argument("--pbip", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--golden", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--snowflake-columns", type=Path,
                        help="CSV export of INFORMATION_SCHEMA.COLUMNS (TABLE_CATALOG, TABLE_SCHEMA, TABLE_NAME, "
                             "COLUMN_NAME, DATA_TYPE) for check-fields when the policy allows no Snowflake access")
    parser.add_argument("--root", type=Path, default=REPO / "migrations")
    args = parser.parse_args(argv)
    try:
        folder = create_migration(args.name, args.pbip, args.config, args.policy, args.root,
                                  golden=args.golden, screenshots=args.screenshots,
                                  snowflake_columns=args.snowflake_columns)
    except MigrationError as exc:
        log.error("not created: %s", exc)
        return 2
    log.info("created %s", folder)
    result = run_preflight(folder)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
