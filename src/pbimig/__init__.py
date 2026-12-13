"""pbi-migrator: Power BI (PBIP) -> Streamlit in Snowflake.

The `pbimig` command dispatches to the subcommands listed in runtime/CLAUDE.md.
Implemented: parse. The others exit with an error until they are built.
"""

import argparse
import logging
import sys
from pathlib import Path

log = logging.getLogger("pbimig")
NOT_BUILT = ["preflight", "inventory", "check-fields", "check-policy", "translate-rules", "synth-data",
             "reconcile", "deploy", "metrics"]


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="pbimig")
    sub = parser.add_subparsers(dest="command", required=True)
    p_parse = sub.add_parser("parse", help="PBIP definitions -> parsed/*.json")
    p_parse.add_argument("--pbip", type=Path, default=Path("input/pbip"))
    p_parse.add_argument("--out", type=Path, default=Path("parsed"))
    for name in NOT_BUILT:
        sub.add_parser(name, help="not built yet")
    args = parser.parse_args(argv)

    if args.command == "parse":
        from pbimig.parse_pbip import ParseError, parse
        try:
            parse(args.pbip, args.out)
        except ParseError as exc:
            log.error("parse failed: %s", exc)
            return 2
        return 0
    log.error("pbimig %s: not implemented yet.", args.command)
    return 1


def entry() -> None:
    sys.exit(main())
