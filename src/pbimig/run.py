"""run: drive a whole migration, phase by phase, and ask the agent only for the AI steps.

    uv run pbimig run [--folder .]

Order, gates and resume come from state.py; this file only knows WHICH commands belong to a phase and what to do
when one fails. How a run can end:
    done         every phase passed or is skipped by the policy
    needs_agent  an AI step is waiting: logs/agent_tasks.json says who, which files to read, which to write.
                 Do it, then start `pbimig run` again: it continues from there
    escalated    a human must decide: output/ESCALATION.md says what blocked the run and how to continue
A failed command is never retried here: plain code gives the same answer twice. Only AI steps are tried again
(3 times at most). `agent` is the hook for the headless launcher: a function (task, folder) that does one AI step.
"""

import json
import logging
from pathlib import Path

from pbimig import state, text_flags, trace
from pbimig.merge_translations import NO_DUCKDB, can_check, result_path
from pbimig.metrics import read_trace
from pbimig.plan import clean
from pbimig.state import MAX_ATTEMPTS, read_json

log = logging.getLogger(__name__)
TASKS = "logs/agent_tasks.json"


class AgentUnavailable(Exception):
    """The AI cannot run at all (no program, not signed in): trying again cannot help, so the run escalates at once."""

# What a human can do about a failure, per phase (written into ESCALATION.md).
NEEDED = {
    "preflight": "Fix the input named above (policy.yaml, input/migration_config.yaml, the PBIP or the Snowflake connection).",
    "parse": "Read the reported text or error in parsed/text_flags.json. Clean it in Power BI, or accept it as harmless text.",
    "plan": "Map the missing table, column or source in input/migration_config.yaml, or change policy.yaml.",
    "translate": "Decide what to do with the item named above: change the measure, or take it out of critical_kpis or "
                 "scope. A missing package: install it on this machine.",
    "synthetic": "Report the error above to the builders of pbi-migrator.",
    "cutover": "Fix the named Snowflake table, column or permission, or change policy.yaml.",
    "reconcile": "Compare output/reconciliation_report.md with Power BI: is the golden export right, or the translation?",
    "deploy": "Check the app in Snowflake (logs/deploy.json lists each step), then fix the named cause.",
    "report": "Check why the report was not written (logs/trace.jsonl).",
}


def commands(folder: Path, phase: str) -> list[list[str]]:
    """The plain-code commands of a phase, in order (runtime/CLAUDE.md, Pipeline table)."""
    f = folder.as_posix()
    return {
        "preflight": [["preflight", "--folder", f]],
        "parse": [["inventory", "--root", f"{f}/input/pbip", "--out", f"{f}/logs"],
                  ["parse", "--pbip", f"{f}/input/pbip", "--out", f"{f}/parsed"]],
        "plan": [["plan", "--folder", f]],
        "translate": [["translate-rules", "--parsed", f"{f}/parsed", "--out", f"{f}/output"]],
        "synthetic": [["synth-data", "--parsed", f"{f}/parsed", "--out", f"{f}/output/app/synthetic"],
                      ["build-pages", "--folder", f]],
        "cutover": [["cutover", "--folder", f]],
        "reconcile": [["reconcile", "--folder", f]],
        "deploy": [["check-policy", "--phase", "deploy", "--folder", f], ["deploy", "--folder", f]],
        "report": [["metrics", "--folder", f]],
    }[phase]


def run_commands(folder: Path, phase: str, call) -> str | None:
    """Run a phase's commands. Returns why the first failing one failed, or None."""
    for argv in commands(folder, phase):
        before = trace.snapshot(folder)
        code = call(argv)
        if code != 0:
            written, _ = trace.changed(before, trace.snapshot(folder))
            return f"pbimig {argv[0]} failed (exit code {code}): {failure_detail(folder, written)}"
    return None


def failure_detail(folder: Path, written: list[str]) -> str:
    """What failed, from the result files this command just wrote (never from an older run's files)."""
    found = []
    for rel in written:
        data = read_json(folder / rel) if rel.endswith(".json") else None
        if not isinstance(data, dict):
            continue
        found += [str(p) for p in data.get("problems") or []]
        for check in (data.get("checks") or []) + (data.get("steps") or []):
            if isinstance(check, dict) and not check.get("passed", check.get("ok", True)):
                found.append(f"{check.get('id', 'step')}: {check.get('detail')}")
        found += [f"{r.get('id')}: {r.get('error') or r.get('status')}" for r in data.get("reports") or []
                  if r.get("status") != "ok"]
        if rel == "logs/deploy.json":
            found.insert(0, f"deploy status {data.get('status')}")
    return "; ".join(dict.fromkeys(found)) or "see the command's own message in the console log"


def dangerous_text(folder: Path) -> str | None:
    """Report text asking for a dangerous action stops the run, until a human has accepted that same text once."""
    flags = [f for f in read_json(folder / "parsed" / "text_flags.json") or [] if f["rule"] in text_flags.DANGEROUS]
    if not flags:
        return None
    reason = "report text asks for a dangerous action: " + \
        ", ".join(sorted({f"{f['item']} {f['field']} ({f['rule']})" for f in flags}))
    events, _ = read_trace(folder / "logs" / "trace.jsonl")
    escalations = [e.get("reason") for e in events if e.get("event") == "escalate"]
    # The proof is the human's file in input/ (the agent cannot write there), not state.json or the trace alone.
    return None if reason in escalations[:state.resolved_up_to(folder, state.load(folder)[0])] else reason


# ---------- AI steps ----------

def failing_visuals(folder: Path) -> list[str]:
    result = read_json(folder / "output" / "reconciliation.json") or {}
    if result.get("passed") or result.get("problems"):  # problems = it could not compare: not a job for the AI
        return []
    return sorted({c["visual"] for c in result.get("comparisons", []) if c["status"] != "pass"})


def agent_tasks(folder: Path, phase: str, attempt: int) -> list[dict]:
    """The AI work still missing in this phase, judged from the files. [] = nothing (left) to do."""
    if phase == "translate":
        data = read_json(folder / "output" / "translations.json") or {}
        left = {v["id"] for v in data.get("visuals", []) if v["status"] == "no_rule"}
        return [task("calc-translator", [rel(folder, p)], [rel(folder, result_path(p))])
                for p in sorted((folder / "output" / "model").glob("batch_*.request.json"))
                if left & {item["visual"] for item in read_json(p) or []}]
    if phase == "reconcile" and failing_visuals(folder):
        return [task("parity-reviewer", ["output/reconciliation.json", "output/reconciliation_report.md",
                                         "output/app/sql/queries.json"], [f"logs/parity_review_{attempt}.md"])]
    if phase == "report" and not (folder / "output" / "MIGRATION_REPORT.md").is_file():
        return [task("report-writer", ["output/report_map.json", "output/metrics.json"], ["output/MIGRATION_REPORT.md"])]
    return []


def task(agent: str, input_files: list[str], output_files: list[str]) -> dict:
    return {"agent": agent, "input_files": input_files, "output_files": output_files}


def rel(folder: Path, path: Path) -> str:
    return path.relative_to(folder).as_posix()


def open_tasks(folder: Path, phase: str, attempt: int) -> dict | None:
    """Write down what the agent must do, so a paused or killed run knows exactly what it was waiting for."""
    tasks = agent_tasks(folder, phase, attempt)
    if not tasks:
        return None
    pending = {"phase": phase, "attempt": attempt, "tasks": tasks}
    if phase == "reconcile":  # needed afterwards for the fix_round event: what was wrong, which files changed
        pending.update(failing_visuals=failing_visuals(folder), files_before=trace.snapshot(folder))
    (folder / TASKS).write_text(json.dumps(pending, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return pending


def ask(agent, pending: dict, folder: Path) -> None:
    for item in pending["tasks"]:
        try:
            agent(item, folder)
        except Exception as exc:  # noqa: BLE001 - whatever went wrong in the agent, the files decide what is missing
            if isinstance(exc, (KeyboardInterrupt, SystemExit, AgentUnavailable)):
                raise
            log.error("run: %s failed: %r", item["agent"], exc)


def collect(folder: Path, pending: dict, call) -> bool:
    """After the AI step: record what it did, and run the plain code that checks and uses it.
    Returns False when a reconcile review changed nothing in output/: running reconcile again would not help."""
    phase = pending["phase"]
    if phase == "reconcile":
        delivered = {t["agent"] for t in pending["tasks"] if all((folder / o).is_file() for o in t["output_files"])}
        before = {name: tuple(sig) for name, sig in pending["files_before"].items()}
        written, removed = trace.changed(before, trace.snapshot(folder))
        record(folder, pending, lambda t: t["agent"] in delivered)
        changes = [p for p in sorted(written + removed) if p.startswith("output/")]
        trace.emit(folder, "fix_round", round=pending["attempt"], failing_visuals=pending["failing_visuals"],
                   changes=changes)
        if not changes:
            return False
        run_commands(folder, phase, call)  # pass or fail: the next look at the files decides
        return True
    if phase == "translate":
        call(["merge-translations", "--folder", folder.as_posix()])  # refused answers stay in the request files
    if phase == "report":
        call(["metrics", "--folder", folder.as_posix()])  # again: now with the report-writer session's usage
    left = [t["input_files"] for t in agent_tasks(folder, phase, pending["attempt"])]
    record(folder, pending, lambda t: t["input_files"] not in left)
    return True


def record(folder: Path, pending: dict, ok) -> None:
    for t in pending["tasks"]:
        trace.emit(folder, "delegate", **t, result="ok" if ok(t) else "failed")


def waiting_still(folder: Path, pending: dict) -> bool:
    """No agent attached: has whoever does the AI steps by hand finished them?"""
    return not all((folder / o).is_file() for t in pending["tasks"] for o in t["output_files"])


def still_wrong(folder: Path, phase: str) -> str:
    """What the last try left open, for the human who has to decide."""
    if phase == "reconcile":
        return f"; still different from Power BI: {', '.join(failing_visuals(folder))}"
    if phase == "translate":
        problems = (read_json(folder / "logs" / "merge_translations.json") or {}).get("problems") or []
        return "".join(f"; {p}" for p in problems)
    return ""


def ai_steps(folder: Path, phase: str, pending: dict | None, agent, call) -> tuple[str | None, list[dict]]:
    """Do this phase's AI work. Returns (why it failed, or None; tasks the run must wait for)."""
    pending = pending or open_tasks(folder, phase, 1)
    if pending and phase == "translate" and not can_check():  # before paying for answers nobody can check
        (folder / TASKS).unlink(missing_ok=True)
        return NO_DUCKDB, []
    while pending:
        if agent:
            try:
                ask(agent, pending, folder)
            except AgentUnavailable as exc:
                (folder / TASKS).unlink(missing_ok=True)
                return f"the AI could not run: {exc}", []
        elif waiting_still(folder, pending):
            return None, pending["tasks"]
        changed = collect(folder, pending, call)
        (folder / TASKS).unlink(missing_ok=True)
        if not changed:
            reviews = ", ".join(o for t in pending["tasks"] for o in t["output_files"])
            return f"the review changed nothing a script can re-check: read {reviews}{still_wrong(folder, phase)}", []
        if agent_tasks(folder, phase, pending["attempt"]) and pending["attempt"] >= MAX_ATTEMPTS:
            names = ", ".join(sorted({t["agent"] for t in pending["tasks"]}))
            return f"{names} did not solve it in {MAX_ATTEMPTS} rounds{still_wrong(folder, phase)}", []
        pending = open_tasks(folder, phase, pending["attempt"] + 1)
    return None, []


# ---------- the run ----------

def run_phase(folder: Path, phase: str, agent, call) -> tuple[str | None, list[dict]]:
    """One phase up to its gate. Returns (problem, tasks to wait for)."""
    pending = read_json(folder / TASKS)
    if not pending or pending.get("phase") != phase:  # not paused here: the plain code runs first
        (folder / TASKS).unlink(missing_ok=True)
        pending = None
        problem = run_commands(folder, phase, call)
        if problem and not (phase == "reconcile" and failing_visuals(folder)):
            return problem, []
        if phase == "parse" and (text := dangerous_text(folder)):
            return text, []
    problem, waiting = ai_steps(folder, phase, pending, agent, call)
    if not problem and not waiting and phase == "reconcile":
        result = read_json(folder / "output" / "reconciliation.json") or {}
        problem = "; ".join(result.get("problems") or []) or None
    return problem, waiting


def escalate(folder: Path, phase: str, reason: str, call) -> dict:
    """Write ESCALATION.md from facts, compute this run's metrics, stop the run."""
    current, _ = state.load(folder)
    done = [p for p in state.PHASES if current["phases"].get(p, {}).get("status") == "passed"]
    number = state.escalation_number(current) + 1
    text = [f"# Escalation: the run stopped at phase `{phase}`", "",
            "## What blocked it", *[f"- {clean(part)}" for part in reason.split("; ")], "",
            "## What a human must do", NEEDED[phase], "",
            "Then create `input/escalation_resolved.yaml` with exactly this, and start `pbimig run` again:", "",
            "```yaml", f"run_id: {current['run_id']}", f"escalation: {number}", "```", "",
            "## Already done", f"Phases passed: {', '.join(done) or 'none'}.", ""]
    path = folder / "output" / "ESCALATION.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(text), encoding="utf-8", newline="\n")
    call(["metrics", "--folder", folder.as_posix()])  # a stopped run is measured too
    state.escalate(folder, phase, reason, NEEDED[phase])
    return result("escalated", phase, reason)


def result(status: str, phase: str | None, detail: str, tasks: list[dict] | None = None) -> dict:
    (log.error if status == "escalated" else log.info)("run: %s%s: %s", status, f" at {phase}" if phase else "", detail)
    return {"status": status, "phase": phase, "detail": detail, "tasks": tasks or []}


def run_pipeline(folder: Path, agent=None, call=None, until: str | None = None) -> dict:
    """until: stop (status "stopped") once that phase has passed, e.g. to look at the app before real data."""
    if call is None:
        from pbimig import main as call  # here, not at the top: the CLI imports this module
    outcome = state.start(folder)
    if not outcome["ok"]:
        return result("escalated", read_json(folder / "state.json").get("escalated_phase"), outcome["detail"])
    while phase := outcome["next_phase"]:
        if until and state.PHASES.index(phase) > state.PHASES.index(until):
            return result("stopped", phase, f"stopped before {phase}, as asked (--until {until})")
        problem, waiting = run_phase(folder, phase, agent, call)
        if waiting:
            names = ", ".join(t["agent"] for t in waiting)
            return result("needs_agent", phase, f"waiting for {names}: see {TASKS}, then start `pbimig run` again", waiting)
        if not problem:
            outcome = state.done(folder, phase)
            problem = None if outcome["ok"] else outcome["detail"]
        if problem:
            return escalate(folder, phase, problem, call)
    return result("done", None, "all phases passed or skipped by policy")
