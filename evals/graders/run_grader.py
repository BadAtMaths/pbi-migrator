"""Grade `pbimig run` (the orchestrator) on evals/datasets/run_cases.jsonl.

Each case gets a fresh tiny_sales migration folder and runs the REAL phase commands. Only two things are fake:
- the AI steps: a scripted agent ("ok" does the job, "fail" does nothing, "nofix" reviews but repairs nothing;
  the translator's "ok" honestly says blocked, "sql" answers with correct SQL, "unsafe" with SQL that reads a file);
- Snowflake (real mode): metadata from the fixture's CSV, rows in DuckDB, deploys on deploy_grader's fake.

A case has steps; each step may first write files (what a human or agent does between runs), then calls run and
compares: status, phase, reason. Every step also checks the trace (phases in order, no gate skipped).
"""

import json
from pathlib import Path

from graders import trace_grader
from graders.cutover_grader import fake_snow
from graders.deploy_grader import FakeSnowflake
from graders.policy_grader import PRESETS, edit_yaml
from graders.reconcile_grader import emulated_snowflake
from graders.state_grader import apply_files

FIXTURE = Path(__file__).parents[1] / "fixtures" / "dev" / "tiny_sales"


# The answer to [Margin %] = MEDIAN(sales[profit]) by region, the measure the run cases leave to the AI.
MEDIAN_SQL = ('SELECT store.region AS "region", MEDIAN(sales.profit) AS "margin_pct" FROM sales '
              'LEFT JOIN store ON sales.store_id = store.store_id WHERE {{store_region}} '
              'GROUP BY store.region HAVING MEDIAN(sales.profit) IS NOT NULL')


class Crash(Exception):
    """Stands for a killed process: nothing after it runs."""


class FakeAgent:
    """Does each AI step the way the case says, in order; the last behaviour repeats."""

    def __init__(self, plan: dict, broken_sql: dict):
        self.plan = {name: list(todo) for name, todo in plan.items()}
        self.broken_sql = broken_sql
        self.calls: list[str] = []

    def __call__(self, task: dict, folder: Path) -> None:
        name = task["agent"]
        self.calls.append(name)
        todo = self.plan.get(name, ["fail"])
        action = todo.pop(0) if len(todo) > 1 else todo[0]
        if action == "crash":
            raise Crash(name)
        if action == "error":
            raise RuntimeError("the agent process failed")
        if action != "fail":
            {"report-writer": self.write_report, "calc-translator": self.translate,
             "parity-reviewer": self.review}[name](task, folder, action)

    def write_report(self, task, folder, _action):
        (folder / "output" / "MIGRATION_REPORT.md").write_text("# Migration report\n", encoding="utf-8")

    def translate(self, task, folder, action):
        """Only reads its request and writes its answer file; whether the answer is used is up to the plain code."""
        sql = {"sql": MEDIAN_SQL, "unsafe": "SELECT * FROM read_csv('policy.yaml')"}.get(action)
        answer = {"status": "translated", "sql": sql, "reason": None} if sql else \
            {"status": "blocked", "sql": None, "reason": "no Snowflake equivalent found"}
        request = json.loads((folder / task["input_files"][0]).read_text(encoding="utf-8"))
        (folder / task["output_files"][0]).write_text(
            json.dumps([{"visual": item["visual"], **answer} for item in request]), encoding="utf-8")

    def review(self, task, folder, action):
        for rel in task["output_files"]:
            (folder / rel).write_text("# Parity review\n", encoding="utf-8")
        if action == "ok":  # stands for a fix applied by plain code: the real agent may not edit queries itself
            swap(folder, {f: [new, old] for f, (old, new) in self.broken_sql.items()})


def swap(folder: Path, edits: dict) -> None:
    for rel, (old, new) in edits.items():
        path = folder / rel
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise ValueError(f"case setup: {old!r} not in {rel}")
        path.write_text(text.replace(old, new), encoding="utf-8")


def make_call(folder: Path, case: dict, ran: list, crash_at: str | None):
    """The `pbimig` command, with Snowflake faked for the steps that use it in real mode."""
    from pbimig import main, trace
    from pbimig.cutover import run_cutover
    from pbimig.deploy import run_deploy
    from pbimig.plan import run_plan
    from pbimig.preflight import run_preflight
    from pbimig.reconcile import run_reconcile

    real = isinstance(case.get("policy"), str)  # a preset name: every preset in use here is real mode
    metadata, apps = fake_snow([], False), FakeSnowflake(**case.get("snowflake", {}))
    rows = emulated_snowflake(FIXTURE / "snowflake_data") if real else None

    def snow(cmd, **kwargs):
        return metadata(cmd) if "INFORMATION_SCHEMA" in " ".join(cmd).upper() else apps(cmd, **kwargs)

    faked = {"preflight": lambda: run_preflight(folder, run=snow)["passed"],
             "plan": lambda: run_plan(folder, run=snow)["passed"],
             "cutover": lambda: run_cutover(folder, run=snow)["passed"],
             "reconcile": lambda: run_reconcile(folder, runner=rows)["passed"],
             "deploy": lambda: run_deploy(folder, run=snow)["status"] == "deployed"}

    def call(argv: list[str]) -> int:
        ran.append(argv[0])
        if argv[0] == crash_at:
            raise Crash(argv[0])
        if real and argv[0] in faked:
            before = trace.snapshot(folder)
            code = 0 if faked[argv[0]]() else 1
            written, _ = trace.changed(before, trace.snapshot(folder))
            trace.emit(folder, "script", cmd="pbimig " + " ".join(argv), exit_code=code, outputs=written)
        else:
            code = main(argv)
        if argv[0] == "translate-rules":
            swap(folder, case.get("break_sql", {}))
        return code
    return call


def check_step(folder: Path, step: dict, outcome: dict, ran: list, agent_calls: list) -> list[str]:
    expect, problems = step["expect"], []
    for key in ("status", "phase"):
        if key in expect and outcome.get(key) != expect[key]:
            problems.append(f"{key}: got {outcome.get(key)!r}, expected {expect[key]!r} [{outcome.get('detail')}]")
    if expect.get("reason", "").lower() not in str(outcome.get("detail", "")).lower():
        problems.append(f"detail does not mention {expect['reason']!r}: {outcome.get('detail')!r}")
    problems += [f"{c} ran, but must not" for c in expect.get("not_run", []) if c in ran]
    problems += [f"{c} did not run" for c in expect.get("run", []) if c not in ran]
    if "agents" in expect and agent_calls != expect["agents"]:
        problems.append(f"agents called {agent_calls}, expected {expect['agents']}")
    for rel_path, text in expect.get("file_has", {}).items():
        path = folder / rel_path
        if not path.is_file() or text not in path.read_text(encoding="utf-8"):
            problems.append(f"{rel_path} does not contain {text!r}")
    if "waiting_for" in expect:
        waiting = [t["agent"] for t in outcome.get("tasks", [])]
        if waiting != expect["waiting_for"] or not (folder / "logs" / "agent_tasks.json").is_file():
            problems.append(f"waiting for {waiting}, expected {expect['waiting_for']} in logs/agent_tasks.json")
    if expect.get("status") == "escalated" and not (folder / "output" / "ESCALATION.md").is_file():
        problems.append("output/ESCALATION.md not written")
    events, bad = trace_grader.load_trace(folder / "logs" / "trace.jsonl")
    trace_problems = bad + trace_grader.grade_events(events)["problems"]
    if expect.get("status") == "needs_agent":  # paused: the current phase is rightly still open
        trace_problems = [p for p in trace_problems if not p.endswith("was started but never ended")]
    problems += [f"trace: {p}" for p in trace_problems]
    for kind, count in expect.get("events", {}).items():
        got = sum(e.get("event") == kind for e in events)
        if got != count:
            problems.append(f"{got} {kind} events, expected {count}")
    return problems


def grade(case: dict, run_pipeline, work: Path) -> dict:
    if run_pipeline is None:
        return {"passed": False, "reason": "run does not exist yet"}
    from pbimig.migration_folder import create_migration

    folder = create_migration(case["id"].replace("_", "-"), FIXTURE / "pbip", FIXTURE / "migration_config.yaml",
                              FIXTURE / "policy.yaml", work, golden=FIXTURE / "golden",
                              snowflake_columns=FIXTURE / "snowflake_columns.csv")
    if "policy" in case:
        edit_yaml(folder / "policy.yaml", PRESETS.get(case["policy"]) if isinstance(case["policy"], str)
                  else case["policy"])
    swap(folder / "input" / "pbip", case.get("pbip", {}))
    for n, step in enumerate(case["steps"], start=1):
        apply_files(folder, step.get("files", {}), step.get("remove", []))
        ran: list[str] = []
        agent = FakeAgent(step["agent"], case.get("break_sql", {})) if "agent" in step else None
        try:
            outcome = run_pipeline(folder, agent=agent, call=make_call(folder, case, ran, step.get("crash_at")))
        except Crash:
            if step.get("expect") is None:
                continue  # the crash is the point of this step
            return {"passed": False, "reason": f"step {n}: crashed"}
        problems = check_step(folder, step, outcome, ran, agent.calls if agent else [])
        if problems:
            return {"passed": False, "reason": f"step {n}: " + "; ".join(problems)}
    return {"passed": True, "reason": "ok"}
