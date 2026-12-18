"""pbi-migrator: Power BI (PBIP) -> Streamlit in Snowflake.

The `pbimig` command dispatches to the subcommands listed in runtime/CLAUDE.md.
Implemented: run (drives all the others), inventory, preflight, parse, plan, check-fields, check-policy, translate-rules, merge-translations, check-translations, synth-data, build-pages,
cutover, reconcile, deploy, metrics, state.
Inside a run (state.json has a run_id) every call records itself in logs/trace.jsonl as a `script` event
(except `run`: the commands it calls record themselves).
"""

import argparse
import logging
import sys
from pathlib import Path

from pbimig import trace

PHASES = ["preflight", "parse", "plan", "translate", "synthetic", "cutover", "reconcile", "deploy", "report"]

log = logging.getLogger("pbimig")
RUN_EXIT_CODES = {"done": 0, "stopped": 0, "escalated": 1, "needs_agent": 3}
NOT_BUILT: list[str] = []  # subcommands listed in runtime/CLAUDE.md but not built yet


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="pbimig")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="the whole migration: every phase in order, pausing for AI steps")
    p_run.add_argument("--folder", type=Path, default=Path("."))
    p_run.add_argument("--until", choices=PHASES, help="stop once this phase has passed")
    p_launch = sub.add_parser("launch", help="the whole migration unattended: run, with each AI step done by a "
                                             "headless Claude Code session (cost in logs/usage.json)")
    p_launch.add_argument("--folder", type=Path, default=Path("."))
    p_launch.add_argument("--until", choices=PHASES, help="stop once this phase has passed")
    p_launch.add_argument("--claude", help="the Claude Code program (default: $PBIMIG_CLAUDE or claude)")
    p_launch.add_argument("--model", help="model for the AI steps (default: Claude Code's own)")
    p_launch.add_argument("--max-usd", type=float, default=3.0, help="spending cap per AI session (default 3)")
    p_inv = sub.add_parser("inventory", help="scan report folders: flags + complexity score per report")
    p_inv.add_argument("--root", type=Path, default=Path("input/pbip"), help="folder with one or many reports")
    p_inv.add_argument("--out", type=Path, default=Path("logs"), help="where inventory.json/.csv/.md go")
    p_pre = sub.add_parser("preflight", help="phase 0: check the migration folder's inputs")
    p_pre.add_argument("--folder", type=Path, default=Path("."))
    p_parse = sub.add_parser("parse", help="PBIP definitions -> parsed/*.json")
    p_parse.add_argument("--pbip", type=Path, default=Path("input/pbip"))
    p_parse.add_argument("--out", type=Path, default=Path("parsed"))
    p_rules = sub.add_parser("translate-rules", help="parsed/*.json -> SQL per visual with the DAX rule library")
    p_rules.add_argument("--parsed", type=Path, default=Path("parsed"))
    p_rules.add_argument("--out", type=Path, default=Path("output"))
    p_merge = sub.add_parser("merge-translations", help="check the AI translator's answers, add the good ones to the app")
    p_merge.add_argument("--folder", type=Path, default=Path("."))
    p_check = sub.add_parser("check-translations", help="the merge's checks on the AI's answers, changing nothing")
    p_check.add_argument("--folder", type=Path, default=Path("."))
    p_plan = sub.add_parser("plan", help="phase 2: check-fields + plan gate + report_map.json + file_plan.md")
    p_plan.add_argument("--folder", type=Path, default=Path("."))
    p_cut = sub.add_parser("cutover", help="phase 5: real field check + cutover gate, then MODE = real")
    p_cut.add_argument("--folder", type=Path, default=Path("."))
    p_fields = sub.add_parser("check-fields", help="phase 2: every needed table/column exists in Snowflake")
    p_fields.add_argument("--folder", type=Path, default=Path("."))
    p_pol = sub.add_parser("check-policy", help="policy gate for a phase (plan, cutover, deploy)")
    p_pol.add_argument("--phase", required=True, choices=["plan", "cutover", "deploy"])
    p_pol.add_argument("--folder", type=Path, default=Path("."))
    p_rec = sub.add_parser("reconcile", help="compare app queries with golden Power BI exports")
    p_rec.add_argument("--folder", type=Path, default=Path("."))
    p_dep = sub.add_parser("deploy", help="deploy the app to Snowflake (policy target only, rollback on failure)")
    p_dep.add_argument("--folder", type=Path, default=Path("."))
    p_dep.add_argument("--dry-run", action="store_true", help="write snowflake.yml and the checks, change nothing")
    p_pages = sub.add_parser("build-pages", help="generate the Streamlit app from the layout + queries")
    p_pages.add_argument("--folder", type=Path, default=Path("."))
    p_met = sub.add_parser("metrics", help="per-run metrics from the run's own files -> output/metrics.json")
    p_met.add_argument("--folder", type=Path, default=Path("."))
    p_state = sub.add_parser("state", help="run progress: start/resume, pass a phase (with evidence), escalate")
    p_state.add_argument("action", choices=["start", "done", "escalate"])
    p_state.add_argument("--phase", choices=["preflight", "parse", "plan", "translate", "synthetic", "cutover",
                                             "reconcile", "deploy", "report"])
    p_state.add_argument("--folder", type=Path, default=Path("."))
    p_state.add_argument("--reason", default="see output/ESCALATION.md", help="escalate: what blocked the run")
    p_state.add_argument("--needed", default="see output/ESCALATION.md", help="escalate: what a human must do")
    p_synth = sub.add_parser("synth-data", help="parsed/*.json -> synthetic CSV per table (no real data)")
    p_synth.add_argument("--parsed", type=Path, default=Path("parsed"))
    p_synth.add_argument("--out", type=Path, default=Path("output/app/synthetic"))
    p_synth.add_argument("--seed", type=int, default=42)
    for name in NOT_BUILT:
        sub.add_parser(name, help="not built yet")
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    if args.command == "run":
        from pbimig.run import run_pipeline
        return RUN_EXIT_CODES[run_pipeline(args.folder, until=args.until)["status"]]
    if args.command == "launch":
        from pbimig.launch import run_launch
        return RUN_EXIT_CODES[run_launch(args.folder, args.until, args.claude, args.model, args.max_usd)["status"]]
    folder = command_folder(args)
    before = trace.snapshot(folder)
    code = run_command(args)
    written, removed = trace.changed(before, trace.snapshot(folder))
    extra = {"removed": removed} if removed else {}
    trace.emit(folder, "script", cmd="pbimig " + " ".join(argv), exit_code=code, outputs=written, **extra)
    return code


def command_folder(args) -> Path:
    """The migration folder a command works in (commands with --parsed / --out work in its parent)."""
    if hasattr(args, "folder"):
        return args.folder
    if hasattr(args, "parsed"):
        return args.parsed.parent
    return args.out.parent if hasattr(args, "out") else Path(".")


def refresh_report_map(folder: Path) -> None:
    """After translate-rules / build-pages: bring report_map.json up to date (once plan has written it)."""
    if (folder / "output" / "report_map.json").is_file():
        from pbimig import report_map
        report_map.refresh(folder)


def run_command(args) -> int:
    if args.command == "preflight":
        from pbimig.preflight import run_preflight
        return 0 if run_preflight(args.folder)["passed"] else 1
    if args.command == "check-fields":
        from pbimig.check_fields import run_check_fields
        from pbimig.yaml_rules import InputError
        missing = [n for n in ("parsed/model.json", "parsed/dependencies.json", "policy.yaml",
                               "input/migration_config.yaml") if not (args.folder / n).exists()]
        if missing:
            log.error("check-fields: missing %s in %s (run `pbimig parse` first)", missing, args.folder)
            return 2
        try:
            return 0 if run_check_fields(args.folder)["passed"] else 1
        except InputError as exc:
            log.error("check-fields: invalid input: %s", exc)
            return 2
    if args.command == "state":
        import json

        from pbimig import state
        if args.action != "start" and not args.phase:
            log.error("state %s needs --phase", args.action)
            return 2
        if args.action == "start":
            outcome = state.start(args.folder)
        elif args.action == "done":
            outcome = state.done(args.folder, args.phase)
        else:
            outcome = state.escalate(args.folder, args.phase, args.reason, args.needed)
        log.info("state: %s", json.dumps(outcome, sort_keys=True))
        return 0 if outcome["ok"] else 1
    if args.command in ("plan", "cutover"):
        from pbimig.cutover import run_cutover
        from pbimig.plan import run_plan
        from pbimig.yaml_rules import InputError
        try:
            outcome = (run_plan if args.command == "plan" else run_cutover)(args.folder)
        except InputError as exc:
            log.error("%s: %s", args.command, exc)
            return 2
        return 0 if outcome["passed"] else 1
    if args.command in ("merge-translations", "check-translations"):
        from pbimig.merge_translations import run_merge
        from pbimig.yaml_rules import InputError
        try:
            return 0 if run_merge(args.folder, dry_run=args.command == "check-translations")["passed"] else 1
        except InputError as exc:
            log.error("%s: %s", args.command, exc)
            return 2
    if args.command == "metrics":
        from pbimig.metrics import run_metrics
        run_metrics(args.folder)
        return 0
    if args.command == "build-pages":
        from pbimig.build_pages import build_pages
        from pbimig.yaml_rules import InputError
        try:
            build_pages(args.folder)
            refresh_report_map(args.folder)
            return 0
        except InputError as exc:
            log.error("build-pages: %s", exc)
            return 2
    if args.command == "deploy":
        from pbimig.deploy import run_deploy
        from pbimig.yaml_rules import InputError
        try:
            return 0 if run_deploy(args.folder, dry_run=args.dry_run)["status"] in ("deployed", "dry_run") else 1
        except InputError as exc:
            log.error("deploy: %s", exc)
            return 2
    if args.command == "reconcile":
        from pbimig.reconcile import run_reconcile
        from pbimig.yaml_rules import InputError
        try:
            return 0 if run_reconcile(args.folder)["passed"] else 1
        except InputError as exc:
            log.error("reconcile: %s", exc)
            return 2
    if args.command == "check-policy":
        from pbimig.policy_gates import check_policy
        return 0 if check_policy(args.folder, args.phase)["passed"] else 1
    if args.command == "inventory":
        from pbimig.inventory import run_inventory
        try:
            result = run_inventory(args.root, args.out)
        except FileNotFoundError as exc:
            log.error("inventory: %s", exc)
            return 2
        unreadable = [r["id"] for r in result["reports"] if r["status"] != "ok"]
        if unreadable:
            log.error("inventory: could not scan %s (see inventory.md)", ", ".join(unreadable))
        return 1 if unreadable or not result["reports"] else 0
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
        refresh_report_map(args.parsed.parent)
        return 0
    if args.command == "synth-data":
        from pbimig.synth_data import SynthError, synth_all
        missing = [n for n in ("model.json", "report.json") if not (args.parsed / n).exists()]
        if missing:
            log.error("synth-data: missing %s in %s (run `pbimig parse` first)", missing, args.parsed)
            return 2
        try:
            result = synth_all(args.parsed, args.out, args.seed)
        except SynthError as exc:
            log.error("synth-data failed: %s", exc)
            return 2
        log.info("synth-data: %s", {t: s["rows"] for t, s in result["tables"].items()})
        return 0
    log.error("pbimig %s: not implemented yet.", args.command)
    return 1


def entry() -> None:
    sys.exit(main())
