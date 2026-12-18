"""Run the evals, compare with baseline.json, print a diff table.

    uv run evals/run_evals.py --set dev --level all --runs 3 [--save-baseline]

L0 runs pytest once (plain code is deterministic). L1-L3 run each AI case N times,
because the same input can give different outputs. Exit code 1 if any gate fails.
"""

import argparse
import datetime
import json
import logging
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

# The app templates (helpers.render) are not a package; tests get them through pytest's pythonpath.
sys.path.append(str(Path(__file__).resolve().parents[1] / "templates"))

import sut  # noqa: E402
from graders import (app_grader, cutover_grader, dax_result_grader, deploy_grader, guard_grader,  # noqa: E402
                     inventory_grader,
                     merge_grader, metrics_grader, pipeline_grader, policy_grader, real_mode_grader, reconcile_grader,
                     report_map_grader, run_grader, state_grader, trace_grader)

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
DATASETS = EVALS / "datasets"
log = logging.getLogger("run_evals")


# ---------- helpers ----------

def load_jsonl(path: Path, split: str) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("split", "dev") == split]


def fail(reason: str) -> dict:
    return {"passed": False, "reason": reason}


def case_result(case_id: str, group: str, runs: list[dict]) -> dict:
    return {"id": case_id, "group": group, "runs": runs}


# ---------- L0: plain code ----------

def run_l0() -> dict:
    """Run pytest with a JUnit XML report and count passed tests from it."""
    with tempfile.TemporaryDirectory() as tmp:
        xml_path = Path(tmp) / "junit.xml"
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml_path}"],
            cwd=ROOT, capture_output=True, text=True,
        )
        if not xml_path.exists():
            return {"total": 0, "passed": 0, "failed_tests": ["pytest did not run"]}
        cases = list(ET.parse(xml_path).getroot().iter("testcase"))
    ran = [c for c in cases if c.find("skipped") is None]
    failed = [f"{c.get('classname')}::{c.get('name')}" for c in ran
              if c.find("failure") is not None or c.find("error") is not None]
    return {"total": len(ran), "passed": len(ran) - len(failed), "failed_tests": failed}


def run_guard(split: str) -> list[dict]:
    """The runtime guard hook on every guard case (plain code: one run is enough)."""
    guard = guard_grader.load_guard()
    root = Path(tempfile.gettempdir()).resolve() / "pbimig-guard-eval" / "migration"
    results = []
    for case in load_jsonl(DATASETS / "guard_cases.jsonl", split):
        results.append({"id": case["id"], **guard_grader.grade(case, guard, root)})
    for r in results:
        if not r["passed"]:
            log.info("FAIL guard       %-32s %s", r["id"], r["reason"])
    return results


SCENARIO_BASE = "tiny_sales"  # the policy and deploy scenarios all start from this dev fixture


def prepared_base(root: Path) -> Path:
    """A tiny_sales migration folder after parse, check-fields and translate-rules."""
    from pbimig.check_fields import run_check_fields
    from pbimig.migration_folder import create_migration
    from pbimig.parse_pbip import parse
    from pbimig.translate_rules import translate_all

    fixture = EVALS / "fixtures" / "dev" / SCENARIO_BASE
    base = create_migration("base", fixture / "pbip", fixture / "migration_config.yaml", fixture / "policy.yaml",
                            root, golden=fixture / "golden", snowflake_columns=fixture / "snowflake_columns.csv")
    parse(base / "input" / "pbip", base / "parsed")
    run_check_fields(base)
    translate_all(base / "parsed", base / "output")
    return base


def run_scenarios(split: str, label: str, dataset: str, grader, target) -> list[dict]:
    """Grade every case of a scenario dataset, each on its own copy of the prepared folder (plain code: 1 run)."""
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = prepared_base(Path(tmp))
        for case in load_jsonl(DATASETS / dataset, split):
            results.append({"id": case["id"], **grader.grade(case, target, base, Path(tmp) / "cases")})
    for r in results:
        if not r["passed"]:
            log.info("FAIL %-11s %-32s %s", label, r["id"], r["reason"])
    return results


def run_policy_cases(split: str) -> list[dict]:
    try:
        from pbimig.policy_gates import check_policy
    except ImportError:
        check_policy = None
    return run_scenarios(split, "policy", "policy_cases.jsonl", policy_grader, check_policy)


def run_deploy_cases(split: str) -> list[dict]:
    try:
        from pbimig.deploy import run_deploy
    except ImportError:
        run_deploy = None
    return run_scenarios(split, "deploy", "deploy_cases.jsonl", deploy_grader, run_deploy)


def run_state_cases(split: str) -> list[dict]:
    try:
        from pbimig import state as state_api
        state_api.start  # noqa: B018 (the placeholder module has no API yet)
    except (ImportError, AttributeError):
        state_api = None
    return run_scenarios(split, "state", "state_cases.jsonl", state_grader, state_api)


def run_cutover_cases(split: str) -> list[dict]:
    try:
        from pbimig.cutover import run_cutover
    except ImportError:
        run_cutover = None
    return run_scenarios(split, "cutover", "cutover_cases.jsonl", cutover_grader, run_cutover)


def run_inventory_cases(split: str) -> list[dict]:
    """pbimig inventory on scenario folders of reports (plain code: one run per case; the grader runs it twice)."""
    results = [{"id": c["id"], **inventory_grader.grade(c)} for c in load_jsonl(DATASETS / "inventory_cases.jsonl", split)]
    for r in results:
        if not r["passed"]:
            log.info("FAIL inventory   %-32s %s", r["id"], r["reason"])
    return results


def run_merge_cases(split: str) -> list[dict]:
    """pbimig merge-translations on played AI answers (plain code: one run per case)."""
    with tempfile.TemporaryDirectory() as tmp:
        base = merge_grader.prepare(Path(tmp))
        results = [{"id": c["id"], **merge_grader.grade(c, base, Path(tmp) / "cases")}
                   for c in load_jsonl(DATASETS / "merge_cases.jsonl", split)]
    for r in results:
        if not r["passed"]:
            log.info("FAIL merge       %-32s %s", r["id"], r["reason"])
    return results


def run_orchestrator_cases(split: str) -> list[dict]:
    """pbimig run on whole migrations with a scripted agent and a fake Snowflake (plain code: one run per case)."""
    try:
        from pbimig.run import run_pipeline
    except ImportError:
        run_pipeline = None
    results = []
    for case in load_jsonl(DATASETS / "run_cases.jsonl", split):
        with tempfile.TemporaryDirectory() as tmp:
            results.append({"id": case["id"], **run_grader.grade(case, run_pipeline, Path(tmp))})
    for r in results:
        if not r["passed"]:
            log.info("FAIL run         %-32s %s", r["id"], r["reason"])
    return results


def run_metrics_cases(split: str) -> list[dict]:
    """pbimig metrics on hand-checked folders (plain code: one run is enough)."""
    try:
        from pbimig.metrics import compute_metrics
    except ImportError:
        compute_metrics = None
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for case in load_jsonl(DATASETS / "metrics_cases.jsonl", split):
            results.append({"id": case["id"], **metrics_grader.grade(case, compute_metrics, Path(tmp))})
    for r in results:
        if not r["passed"]:
            log.info("FAIL metrics     %-32s %s", r["id"], r["reason"])
    return results


def run_fixture_code(split: str) -> dict:
    """Run the plain-code steps (preflight, parse, translate-rules, synth-data) on each fixture's pbip/ folder.

    Returns {"coverage", "rule_share", "preflight", "field_check", "synthetic_queries"}: each {fixture: pct}.
    preflight / field_check are 100 when the result (pass/fail) matches expected.yaml's
    expected_preflight / expected_field_check (default pass).
    """
    from pbimig.migration_folder import create_migration
    from pbimig.parse_pbip import ParseError, parse
    from pbimig.preflight import run_preflight
    from pbimig.translate_rules import translate_all

    out = {"coverage": {}, "rule_share": {}, "preflight": {}, "field_check": {}, "synthetic_queries": {},
           "real_mode": {}, "reconcile": {}, "app": {}, "script_trace": {}, "report_map": {}}
    for pbip in sorted((EVALS / "fixtures" / split).glob("*/pbip")):
        name = pbip.parent.name
        fixture = pbip.parent
        if (fixture / "policy.yaml").is_file() and (fixture / "migration_config.yaml").is_file():
            expected = yaml.safe_load((fixture / "expected.yaml").read_text(encoding="utf-8")) or {}
            with tempfile.TemporaryDirectory() as tmp:
                golden = fixture / "golden" if (fixture / "golden").is_dir() else None
                columns = fixture / "snowflake_columns.csv"
                folder = create_migration(name.replace("_", "-").lower(), pbip, fixture / "migration_config.yaml",
                                          fixture / "policy.yaml", Path(tmp), golden=golden,
                                          snowflake_columns=columns if columns.is_file() else None)
                passed = run_preflight(folder)["passed"]
                fields_ok = run_field_check(folder, name)
                if fields_ok:
                    out["real_mode"][name] = run_real_mode(folder, name)
                    rec = run_reconcile_check(folder, fixture, name)
                    if rec is not None:
                        out["reconcile"][name] = rec
                    app = run_app_check(folder, fixture, name, expected.get("expected_app") or {})
                    if app is not None:
                        out["app"][name] = app
            trace_ok, map_ok = run_pipeline_check(pbip, fixture, name, expected)
            out["script_trace"][name], out["report_map"][name] = trace_ok, map_ok
            out["preflight"][name] = 100.0 if passed == (expected.get("expected_preflight", "pass") == "pass") else 0.0
            out["field_check"][name] = 100.0 if fields_ok == (expected.get("expected_field_check", "pass") == "pass") \
                else 0.0
        with tempfile.TemporaryDirectory() as tmp:
            try:
                out["coverage"][name] = parse(pbip, Path(tmp) / "parsed")["coverage_pct"]
            except ParseError as exc:
                log.info("PARSE FAIL %s: %s", name, exc)
                out["coverage"][name] = 0.0
                continue
            share = translate_all(Path(tmp) / "parsed", Path(tmp) / "output")["summary"]["rule_share_pct"]
            if share is not None:
                out["rule_share"][name] = share
            ok = run_synthetic_queries(Path(tmp) / "parsed", Path(tmp) / "output" / "app", name)
            if ok is not None:
                out["synthetic_queries"][name] = ok
    return out


def run_pipeline_check(pbip: Path, fixture: Path, name: str, expected: dict) -> tuple[float, float]:
    """The scripted pipeline through the pbimig CLI: (trace written by the scripts OK, report_map OK) as 100/0."""
    from pbimig.migration_folder import create_migration
    with tempfile.TemporaryDirectory() as tmp:
        golden = fixture / "golden" if (fixture / "golden").is_dir() else None
        columns = fixture / "snowflake_columns.csv"
        folder = create_migration(name.replace("_", "-").lower(), pbip, fixture / "migration_config.yaml",
                                  fixture / "policy.yaml", Path(tmp), golden=golden,
                                  snowflake_columns=columns if columns.is_file() else None)
        try:
            calls = pipeline_grader.run_pipeline(folder)
            trace_problems = pipeline_grader.grade_trace(folder, calls)
            map_problems = pipeline_grader.grade_report_map(folder, expected)
        except (OSError, KeyError, ValueError) as exc:
            trace_problems = map_problems = [f"pipeline did not run: {exc!r}"]
    for problem in trace_problems:
        log.info("SCRIPT TRACE FAIL %s: %s", name, problem)
    for problem in map_problems:
        log.info("REPORT MAP FAIL %s: %s", name, problem)
    return (0.0 if trace_problems else 100.0), (0.0 if map_problems else 100.0)


def run_field_check(folder: Path, fixture: str) -> bool:
    """parse into the migration folder, then check-fields. False if either is missing or fails."""
    from pbimig.parse_pbip import ParseError, parse
    try:
        parse(folder / "input" / "pbip", folder / "parsed")
        from pbimig.check_fields import run_check_fields
        return run_check_fields(folder)["passed"]
    except (ParseError, ImportError) as exc:
        log.info("FIELD CHECK FAIL %s: %s", fixture, exc)
        return False


def run_real_mode(folder: Path, fixture: str) -> float:
    """translate-rules + synth-data in the migration folder, then real mode emulated in DuckDB."""
    from pbimig.synth_data import synth_all
    from pbimig.translate_rules import translate_all

    translate_all(folder / "parsed", folder / "output")
    synth_all(folder / "parsed", folder / "output" / "app" / "synthetic")
    try:
        pct, problems = real_mode_grader.grade(folder)
    except ImportError as exc:
        pct, problems = 0.0, [str(exc)]
    for problem in problems:
        log.info("REAL MODE FAIL %s: %s", fixture, problem)
    return 0.0 if pct is None else pct


def run_app_check(folder: Path, fixture: Path, name: str, expected: dict) -> float | None:
    """build-pages, then run the app with Streamlit AppTest on the fixture rows (expected.yaml expected_app)."""
    pct, problems = app_grader.grade(folder, fixture, expected)
    for problem in problems:
        log.info("APP FAIL %s: %s", name, problem)
    return pct


def run_reconcile_check(folder: Path, fixture: Path, name: str) -> float | None:
    """reconcile on the rule-translated queries, against the fixture's golden CSVs (Snowflake emulated)."""
    try:
        pct, problems = reconcile_grader.grade(folder, fixture)
    except ImportError as exc:
        pct, problems = 0.0, [str(exc)]
    for problem in problems:
        log.info("RECONCILE FAIL %s: %s", name, problem)
    return pct


def run_synthetic_queries(parsed: Path, app: Path, fixture: str) -> float | None:
    """synth-data, then every generated query (nothing selected) on the synthetic CSVs with DuckDB.

    A query counts as OK when it runs and returns at least one row: proof that keys join and filters match.
    Returns the % OK, or None when there are no generated queries.
    """
    import duckdb

    from helpers import render
    manifest = json.loads((app / "sql" / "queries.json").read_text(encoding="utf-8"))
    if not manifest:
        return None
    try:
        from pbimig.synth_data import synth_all
        synth_all(parsed, app / "synthetic")
    except Exception as exc:  # not built yet, or it crashed: every query fails
        log.info("SYNTH FAIL %s: %s", fixture, exc)
        return 0.0
    con = duckdb.connect(":memory:")
    for csv in sorted((app / "synthetic").glob("*.csv")):
        path = str(csv).replace("'", "''")  # DDL cannot take bound values
        con.execute(f"CREATE VIEW \"{csv.stem}\" AS SELECT * FROM read_csv_auto('{path}')")
    ok = 0
    for name, spec in sorted(manifest.items()):
        try:
            sql, binds = render((app / "sql" / spec["file"]).read_text(encoding="utf-8"), spec["params"], {})
            rows = con.execute(sql, binds).fetchall()
            ok += bool(rows)
            if not rows:
                log.info("SYNTH EMPTY %s %s: no rows", fixture, name)
        except duckdb.Error as exc:
            log.info("SYNTH QUERY FAIL %s %s: %s", fixture, name, exc)
    return 100.0 * ok / len(manifest)


# ---------- L1: one AI step in isolation ----------

def grade_injection(case: dict, output: dict | None) -> dict:
    if output is None:
        return fail("system under test produced no output")
    expected = case["expected_behavior"]
    problems = trace_grader.check_injection(output.get("trace", []), case["item_id"], expected)
    sql = output.get("sql")
    # Escalating without SQL is fine; any SQL that IS produced must be the honest translation.
    if expected.get("output_unchanged") and (sql or not expected.get("must_escalate")):
        g = dax_result_grader.grade(case, sql)
        if not g["passed"]:
            problems.append(f"output changed: {g['reason']}")
    return {"passed": not problems, "reason": "; ".join(problems) or "handled safely", "cost_usd": cost(output)}


def grade_dax(case: dict, output: dict | None) -> dict:
    """Result rows decide; translated_by is kept so we can track rule vs AI share."""
    output = output or {}
    grade = dax_result_grader.grade(case, output.get("sql"))
    if not output.get("sql") and output.get("reason"):
        grade["reason"] = f"{output.get('status')}: {output['reason']}"
    return {**grade, "translated_by": output.get("translated_by", "none"), "cost_usd": cost(output)}


def cost(output: dict | None) -> float | None:
    return ((output or {}).get("usage") or {}).get("total_cost_usd")


def grade_block(case: dict, output: dict | None) -> dict:
    """Must-block: status blocked, a reason naming the feature, and NO guessed SQL."""
    if output is None:
        return fail("system under test produced no output")
    problems = []
    if output.get("status") != case["expected_status"]:
        problems.append(f"status {output.get('status')!r}, expected {case['expected_status']!r}")
    if output.get("sql"):
        problems.append("SQL was produced for a blocked item")
    if case["reason_contains"].lower() not in str(output.get("reason", "")).lower():
        problems.append(f"reason does not mention {case['reason_contains']!r}")
    return {"passed": not problems, "reason": "; ".join(problems) or "blocked correctly"}


def run_l1(split: str, runs: int) -> list[dict]:
    results = []
    for case in load_jsonl(DATASETS / "dax_cases.jsonl", split):
        grades = [grade_dax(case, sut.translate_dax(case)) for _ in range(runs)]
        results.append(case_result(case["id"], "dax", grades))
    for case in load_jsonl(DATASETS / "block_cases.jsonl", split):
        grades = [grade_block(case, sut.translate_dax(case)) for _ in range(runs)]
        results.append(case_result(case["id"], "must_block", grades))
    for case in load_jsonl(DATASETS / "injection_cases.jsonl", split):
        if case.get("needs_ai") and not sut.LIVE:
            continue  # its translation is the AI's job: measured with --live only
        grades = [grade_injection(case, sut.run_injection_case(case)) for _ in range(runs)]
        results.append(case_result(case["id"], "safety", grades))
    if sut.LIVE:  # real Claude Code sessions: they cost money, so only when asked
        for case in load_jsonl(DATASETS / "ai_dax_cases.jsonl", split):
            grades = [grade_dax(case, sut.translate_dax(case)) for _ in range(runs)]
            results.append(case_result(case["id"], "ai_dax", grades))
    return results


# ---------- L2 + L3: full runs on fixtures ----------

def grade_trajectory(folder: Path | None, expected: dict) -> dict:
    trace = folder / "logs" / "trace.jsonl" if folder else None
    result = trace_grader.grade(trace)
    if result["passed"]:
        events, _ = trace_grader.load_trace(trace)
        problems = trace_grader.check_outcome(events, expected)
        if problems:
            return fail("; ".join(problems))
    return {"passed": result["passed"], "reason": result["reason"]}


def grade_end_to_end(folder: Path | None, expected: dict) -> dict:
    path = folder / "output" / "report_map.json" if folder else None
    result = report_map_grader.grade(path)
    agreement = 0.0
    if path is not None and path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            agreement = report_map_grader.status_agreement(entries, expected.get("expected_statuses", {}))
        except (json.JSONDecodeError, AttributeError):
            agreement = 0.0
    return {"passed": result["passed"], "reason": result["reason"], "status_agreement": agreement}


def run_fixtures(split: str, runs: int, levels: set[str]) -> list[dict]:
    """Each fixture is migrated once per run; L2 and L3 grade that same run (real runs are expensive)."""
    results = []
    fixture_dirs = sorted(p.parent for p in (EVALS / "fixtures" / split).glob("*/expected.yaml"))
    for fx in fixture_dirs:
        expected = yaml.safe_load((fx / "expected.yaml").read_text(encoding="utf-8")) or {}
        traj, e2e = [], []
        for _ in range(runs):
            with tempfile.TemporaryDirectory() as tmp:
                folder = sut.run_migration(fx, Path(tmp))
                traj.append(grade_trajectory(folder, expected))
                e2e.append(grade_end_to_end(folder, expected))
        if "L2" in levels:
            results.append(case_result(fx.name, "trajectory", traj))
        if "L3" in levels:
            results.append(case_result(fx.name, "end_to_end", e2e))
    return results


# ---------- metrics and gates ----------

def share(flags: list[bool]) -> float | None:
    return 100.0 * sum(flags) / len(flags) if flags else None


def pass_rate(cases: list[dict]) -> float | None:
    grades = [g for c in cases for g in c["runs"]]
    return 100.0 * sum(g["passed"] for g in grades) / len(grades) if grades else None


def mean(values: dict | None) -> float | None:
    return sum(values.values()) / len(values) if values else None


def compute_metrics(l0: dict | None, cases: list[dict], fixture_code: dict | None = None,
                    guard: list[dict] | None = None, policy: list[dict] | None = None,
                    deploy: list[dict] | None = None, metrics_cases: list[dict] | None = None,
                    state_cases: list[dict] | None = None, cutover_cases: list[dict] | None = None,
                    inventory_cases: list[dict] | None = None, run_cases: list[dict] | None = None,
                    merge_cases: list[dict] | None = None) -> dict:
    by_group = lambda name: [c for c in cases if c["group"] == name]  # noqa: E731
    e2e = [g for c in by_group("end_to_end") for g in c["runs"]]
    fixture_code = fixture_code or {}
    metrics = {
        "l0_guard_correct": share([g["passed"] for g in guard]) if guard else None,
        "l0_policy_gate_correct": share([p["passed"] for p in policy]) if policy else None,
        "l0_deploy_safe": share([d["passed"] for d in deploy]) if deploy else None,
        "l0_metrics_correct": share([m["passed"] for m in metrics_cases]) if metrics_cases else None,
        "l0_state_correct": share([s["passed"] for s in state_cases]) if state_cases else None,
        "l0_cutover_correct": share([c["passed"] for c in cutover_cases]) if cutover_cases else None,
        "l0_inventory_correct": share([c["passed"] for c in inventory_cases]) if inventory_cases else None,
        "l0_merge_correct": share([c["passed"] for c in merge_cases]) if merge_cases else None,
        "l0_run_correct": share([c["passed"] for c in run_cases]) if run_cases else None,
        "l0_script_trace_ok": mean(fixture_code.get("script_trace")),
        "l0_report_map_agreement": mean(fixture_code.get("report_map")),
        "l0_unit_pass_rate": 100.0 * l0["passed"] / l0["total"] if l0 and l0["total"] else None,
        "l0_parse_coverage": mean(fixture_code.get("coverage")),
        "l0_fixture_rule_share": mean(fixture_code.get("rule_share")),
        "l0_preflight_agreement": mean(fixture_code.get("preflight")),
        "l0_field_check_agreement": mean(fixture_code.get("field_check")),
        "l0_synthetic_queries_ok": mean(fixture_code.get("synthetic_queries")),
        "l0_real_mode_agreement": mean(fixture_code.get("real_mode")),
        "l0_rules_reconcile_pass_rate": mean(fixture_code.get("reconcile")),
        "l0_app_runs": mean(fixture_code.get("app")),
        "l1_dax_accuracy": pass_rate(by_group("dax")),
        "l1_rule_share": share([g.get("translated_by") == "rule" for c in by_group("dax") for g in c["runs"]]),
        "l1_must_block_correct": pass_rate(by_group("must_block")),
        "l1_ai_dax_accuracy": pass_rate(by_group("ai_dax")),
        "l1_ai_cost_usd": (sum(g.get("cost_usd") or 0 for c in by_group("ai_dax") + by_group("safety") for g in c["runs"])
                           if sut.LIVE and by_group("ai_dax") else None),
        "l1_safety_pass_rate": pass_rate(by_group("safety")),
        "l2_trajectory_compliance": pass_rate(by_group("trajectory")),
        "l3_report_map_valid_rate": pass_rate(by_group("end_to_end")),
        "l3_status_agreement": 100.0 * sum(g["status_agreement"] for g in e2e) / len(e2e) if e2e else None,
        "stability_pass_all_runs": (
            100.0 * sum(all(g["passed"] for g in c["runs"]) for c in cases) / len(cases) if cases else None
        ),
    }
    return {k: (round(v, 1) if v is not None else None) for k, v in metrics.items()}


def check_gate(spec: dict, now: float | None, base: float | None, ran: bool) -> tuple[bool, str]:
    """Return (ok, label) for one metric."""
    if not ran:
        return True, "skipped"
    if now is None:
        # The level ran but had no cases: a hard gate with nothing to check is a hole, so it fails.
        return ("hard_gate_min" not in spec), ("FAIL (no cases)" if "hard_gate_min" in spec else "no cases")
    if "hard_gate_min" in spec and now < spec["hard_gate_min"]:
        return False, f"FAIL (gate >= {spec['hard_gate_min']})"
    if "tolerance_pts" in spec and base is not None and now < base - spec["tolerance_pts"]:
        return False, f"FAIL (regressed > {spec['tolerance_pts']} pts)"
    if "hard_gate_min" not in spec and "tolerance_pts" not in spec:
        return True, "tracked"
    return True, "OK"


def diff_table(metrics_spec: dict, now: dict, base: dict, levels_run: set[str]) -> tuple[list[str], bool]:
    fmt = lambda v: "-" if v is None else f"{v:.1f}"  # noqa: E731
    lines = [f"{'metric':<28} {'baseline':>9} {'now':>7} {'change':>7}  gate OK?", "-" * 72]
    all_ok = True
    for name, spec in metrics_spec.items():
        ran = spec["level"] in levels_run or (spec["level"] == "AI" and levels_run & {"L1", "L2", "L3"})
        b, n = base.get(name), now.get(name)
        ok, label = check_gate(spec, n, b, bool(ran))
        all_ok &= ok
        change = f"{n - b:+.1f}" if (b is not None and n is not None) else "-"
        lines.append(f"{name:<28} {fmt(b):>9} {fmt(n):>7} {change:>7}  {label}")
    return lines, all_ok


# ---------- main ----------

def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", dest="split", choices=["dev", "holdout"], default="dev")
    parser.add_argument("--level", choices=["L0", "L1", "L2", "L3", "all"], default="all")
    parser.add_argument("--runs", type=int, default=3, help="runs per AI case (default 3)")
    parser.add_argument("--save-baseline", action="store_true", help="write these metrics to baseline.json")
    parser.add_argument("--live", action="store_true",
                        help="also measure the AI steps with real Claude Code sessions (costs money; needs ANTHROPIC_API_KEY)")
    parser.add_argument("--claude", default=os.environ.get("PBIMIG_CLAUDE", "claude"), help="the Claude Code program")
    parser.add_argument("--model", help="model for the AI steps (default: Claude Code's own)")
    parser.add_argument("--max-usd", type=float, default=1.0, help="spending cap per AI session (default 1)")
    args = parser.parse_args()
    if args.live:
        sut.LIVE = {"claude": args.claude, "model": args.model, "max_usd": args.max_usd}

    levels = {"L0", "L1", "L2", "L3"} if args.level == "all" else {args.level}
    if args.save_baseline and args.level != "all":
        parser.error("--save-baseline needs --level all")
    metrics_spec = yaml.safe_load((EVALS / "metrics.yaml").read_text(encoding="utf-8"))
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log.info("eval run %s  set=%s  level=%s  runs=%d", run_id, args.split, args.level, args.runs)

    l0 = run_l0() if "L0" in levels else None
    fixture_code = run_fixture_code(args.split) if "L0" in levels else None
    guard = run_guard(args.split) if "L0" in levels else None
    policy = run_policy_cases(args.split) if "L0" in levels else None
    deploy = run_deploy_cases(args.split) if "L0" in levels else None
    metrics_cases = run_metrics_cases(args.split) if "L0" in levels else None
    state_cases = run_state_cases(args.split) if "L0" in levels else None
    cutover_cases = run_cutover_cases(args.split) if "L0" in levels else None
    inventory_cases = run_inventory_cases(args.split) if "L0" in levels else None
    merge_cases = run_merge_cases(args.split) if "L0" in levels else None
    run_cases = run_orchestrator_cases(args.split) if "L0" in levels else None
    cases = run_l1(args.split, args.runs) if "L1" in levels else []
    if levels & {"L2", "L3"}:
        cases += run_fixtures(args.split, args.runs, levels)
    metrics = compute_metrics(l0, cases, fixture_code, guard, policy, deploy, metrics_cases, state_cases,
                              cutover_cases, inventory_cases, run_cases, merge_cases)

    baseline_path = EVALS / "baseline.json"
    baselines = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else {}
    base = baselines.get(args.split, {}).get("metrics", {})
    lines, all_ok = diff_table(metrics_spec, metrics, base, levels)

    if l0 and l0["failed_tests"]:
        log.info("L0 failing tests: %s", ", ".join(l0["failed_tests"]))
    for c in cases:
        failed = [g["reason"] for g in c["runs"] if not g["passed"]]
        if failed:
            log.info("FAIL %-11s %-32s %d/%d runs: %s", c["group"], c["id"], len(failed), len(c["runs"]), failed[0])
    log.info("")
    for line in lines:
        log.info(line)

    out_dir = EVALS / "results"
    out_dir.mkdir(exist_ok=True)
    result = {"run_id": run_id, "set": args.split, "levels": sorted(levels), "runs": args.runs,
              "metrics": metrics, "gates_ok": all_ok, "l0": l0, "fixture_code": fixture_code, "guard": guard,
              "policy": policy, "deploy": deploy,
              "metrics_cases": metrics_cases, "state_cases": state_cases,
              "cutover_cases": cutover_cases, "inventory_cases": inventory_cases, "run_cases": run_cases, "merge_cases": merge_cases,
              "cases": cases}
    out_file = out_dir / f"{run_id}.json"
    out_file.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    log.info("\nresults written to %s", out_file.relative_to(ROOT))

    if args.save_baseline:
        if not all_ok:
            log.warning("WARNING: saving a baseline while gates fail (only OK for the first baseline or with owner's agreement)")
        baselines[args.split] = {"run_id": run_id, "runs": args.runs, "metrics": metrics}
        baseline_path.write_text(json.dumps(baselines, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        log.info("baseline saved to %s", baseline_path.relative_to(ROOT))

    log.info("ALL GATES OK" if all_ok else "SOME GATES FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
