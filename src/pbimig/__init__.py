"""pbi-migrator: Power BI (PBIP) -> Streamlit in Snowflake.

The `pbimig` command dispatches to the subcommands listed in runtime/CLAUDE.md.
Implemented: preflight, parse, translate-rules. The others exit with an error until they are built.
"""

import argparse
import logging
import sys
from pathlib import Path

log = logging.getLogger("pbimig")
NOT_BUILT = ["inventory","check-fields", "check-policy", "synth-data",
             "reconcile", "deploy", "metrics"]


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="pbimig")
    sub = parser.add_subparsers(dest="command", required=True)
    p_pre = sub.add_parser("preflight", help="phase 0: check the migration folder's inputs")
    p_pre.add_argument("--folder", type=Path, default=Path("."))
    p_parse = sub.add_parser("parse", help="PBIP definitions -> parsed/*.json")
    p_parse.add_argument("--pbip", type=Path, default=Path("input/pbip"))
    p_parse.add_argument("--out", type=Path, default=Path("parsed"))
    p_rules = sub.add_parser("translate-rules", help="parsed/*.json -> SQL per visual with the DAX rule library")
    p_rules.add_argument("--parsed", type=Path, default=Path("parsed"))
    p_rules.add_argument("--out", type=Path, default=Path("output"))
    for name in NOT_BUILT:
        sub.add_parser(name, help="not built yet")
    args = parser.parse_args(argv)

    if args.command == "preflight":
        from pbimig.preflight import run_preflight
        return 0 if run_preflight(args.folder)["passed"] else 1
    if args.command == "parse":
        from pbimig.parse_pbip import ParseError, parse
        try:
            parse(args.pbip, args.out)
        except ParseError as exc:
            log.error("parse failed: %s", exc)
            return 2
        return 0
    if args.command == "translate-rules":
        from pbimig.translate_rules import translate_all
        missing = [n for n in ("model.json", "report.json", "dependencies.json") if not (args.parsed / n).exists()]
        if missing:
            log.error("translate-rules: missing %s in %s (run `pbimig parse` first)", missing, args.parsed)
            return 2
        translate_all(args.parsed, args.out)
        return 0
    log.error("pbimig %s: not implemented yet.", args.command)
    return 1


def entry() -> None:
    sys.exit(main())
