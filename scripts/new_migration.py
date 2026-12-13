"""Create migrations/<report>/ from runtime/ plus the report inputs.

Not built yet. Will also run the preflight: refuse a PBIX, require the PBIP definition files.
"""

import logging
import sys

log = logging.getLogger(__name__)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    log.error("new_migration.py is not implemented yet.")
    sys.exit(1)
