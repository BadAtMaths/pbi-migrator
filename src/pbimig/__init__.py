"""pbi-migrator: Power BI (PBIP) -> Streamlit in Snowflake.

The `pbimig` command will dispatch to the subcommands listed in runtime/CLAUDE.md
(preflight, inventory, parse, ...). None are built yet.
"""

import logging
import sys

log = logging.getLogger("pbimig")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log.error("pbimig: no subcommands are implemented yet.")
    sys.exit(1)
