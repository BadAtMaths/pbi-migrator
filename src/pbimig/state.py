"""state: run progress, resume after a crash, and gates that need evidence (CLAUDE.md practices 6, 12, 14).

    uv run pbimig state start                    -> run_id, status, next_phase (resume point)
    uv run pbimig state done --phase <phase>     -> pass the phase only if its evidence file proves it
    uv run pbimig state escalate --phase <phase> -> stop the run (needs output/ESCALATION.md)

state.json records progress, but it is never trusted on its own: `start` re-checks the evidence of every
passed phase, so a crash, a deleted file or a hand-edited state.json can never skip a gate.
The policy (not the agent) decides which phases are skipped: cutover/reconcile without real data,
deploy unless allowed. An escalated run resumes only when a human writes input/escalation_resolved.yaml
with this run's run_id (the agent cannot write input/). One resolution covers one escalation: a later one in the
same run needs `escalation: <its number>` too, so an old file never waves a new problem through.
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from pbimig import trace
from pbimig.policy_gates import check_blocked_required, load_inputs
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
PHASES = ["preflight", "parse", "plan", "translate", "synthetic", "cutover", "reconcile", "deploy", "report"]
MAX_ATTEMPTS = 3  # first try + 2 retries (runtime rule 9), then escalate


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except json.JSONDecodeError:
        return None


def passed_file(folder: Path, rel: str, what: str) -> list[str]:
    data = read_json(folder / rel)
    if data is None:
        return [f"{rel} missing (run {what})"]
    return [] if data.get("passed") is True else [f"{rel} says not passed"]


def exists(folder: Path, *rels: str) -> list[str]:
    return [f"{rel} missing" for rel in rels if not (folder / rel).is_file()]


# ---------- evidence per phase ----------

def evidence(folder: Path, phase: str, policy: dict) -> list[str]:
    """Problems that keep `phase` from counting as passed; [] = proven by files."""
    if phase == "preflight":
        return passed_file(folder, "logs/preflight.json", "`pbimig preflight`")
    if phase == "parse":
        summary = read_json(folder / "parsed" / "parse_summary.json")
        if summary is None:
            return ["parsed/parse_summary.json missing (run `pbimig parse`)"]
        minimum = policy.get("min_parse_coverage_pct", 100)
        coverage = summary.get("coverage_pct") or 0
        return [] if coverage >= minimum else [f"parse coverage {coverage}% is below the policy minimum {minimum}%"]
    if phase == "plan":
        return passed_file(folder, "parsed/field_map.json", "`pbimig plan`") + \
            passed_file(folder, "logs/policy_plan.json", "`pbimig plan`") + \
            exists(folder, "output/report_map.json", "parsed/file_plan.md")
    if phase == "translate":
        return translate_evidence(folder)
    if phase == "synthetic":
        return exists(folder, "output/app/synthetic/manifest.json", "output/pages.json", "output/app/streamlit_app.py")
    if phase == "cutover":
        layer = folder / "output" / "app" / "data_layer.py"
        real = layer.is_file() and re.search(r'^MODE = "real"$', layer.read_text(encoding="utf-8"), re.MULTILINE)
        return passed_file(folder, "logs/policy_cutover.json", "`pbimig check-policy --phase cutover`") + \
            ([] if real else ['output/app/data_layer.py is not MODE = "real"'])
    if phase == "reconcile":
        return passed_file(folder, "output/reconciliation.json", "`pbimig reconcile`")
    if phase == "deploy":
        status = (read_json(folder / "logs" / "deploy.json") or {}).get("status")
        return [] if status == "deployed" else [f"logs/deploy.json status is {status} (expected deployed)"]
    if phase == "report":
        return exists(folder, "output/metrics.json", "output/MIGRATION_REPORT.md")
    raise ValueError(f"unknown phase {phase!r}")


def translate_evidence(folder: Path) -> list[str]:
    translations = read_json(folder / "output" / "translations.json")
    deps = read_json(folder / "parsed" / "dependencies.json")
    if translations is None or deps is None:
        return ["output/translations.json or parsed/dependencies.json missing (run `pbimig translate-rules`)"]
    problems = [f"in-scope measure {m} has no status" for m in deps.get("in_scope_measures", [])
                if m not in translations.get("measures", {})]
    ctx, input_problems = load_inputs(folder)
    if ctx is None:
        return problems + input_problems
    blocked = check_blocked_required(ctx)
    return problems + ([] if blocked["passed"] else [blocked["detail"]])


def skipped_reason(phase: str, policy: dict) -> str | None:
    mode = policy.get("max_data_mode")
    if phase in ("cutover", "reconcile") and mode != "real":
        return f"skipped by policy: max_data_mode is {mode}"
    if phase == "deploy" and not (mode == "real" and (policy.get("deploy") or {}).get("allowed") is True):
        return "skipped by policy: deploy is not allowed"
    return None


# ---------- state file ----------

def load(folder: Path) -> tuple[dict, dict]:
    try:
        policy = load_yaml(folder / "policy.yaml")
    except InputError:
        policy = {}
    state = read_json(folder / "state.json") or {}
    state.setdefault("phases", {})
    return state, policy


def save(folder: Path, state: dict) -> None:
    (folder / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8", newline="\n")


def next_phase(folder: Path, state: dict, policy: dict) -> str | None:
    """The first phase that is neither skipped by policy nor passed with evidence still in place."""
    for phase in PHASES:
        if skipped_reason(phase, policy):
            continue
        if state["phases"].get(phase, {}).get("status") != "passed" or evidence(folder, phase, policy):
            return phase
    return None


def result(state: dict, ok: bool, detail: str, must_escalate: bool = False) -> dict:
    return {"ok": ok, "run_id": state.get("run_id"), "status": state.get("status"),
            "next_phase": state.get("next_phase"), "must_escalate": must_escalate, "detail": detail}


def refresh(folder: Path, state: dict, policy: dict) -> None:
    """Mark skipped and stale phases, then the resume point and the run status."""
    for phase in PHASES:
        entry = state["phases"].setdefault(phase, {"status": "pending", "attempts": 0})
        reason = skipped_reason(phase, policy)
        if reason:
            entry.update(status="skipped", detail=reason)
        elif entry.get("status") == "skipped":
            entry.update(status="pending", detail=None)
        elif entry.get("status") == "passed" and evidence(folder, phase, policy):
            entry.update(status="stale", detail="evidence missing or changed: redo this phase")
    state["next_phase"] = next_phase(folder, state, policy)
    if state.get("status") != "escalated":
        state["status"] = "done" if state["next_phase"] is None else "running"


# ---------- trace: the phase events come from here, not from the agent ----------

def open_next(folder: Path, state: dict) -> None:
    """phase_start for the resume point, unless that phase is already open (resume after a crash)."""
    phase = state.get("next_phase")
    if not phase or state.get("status") != "running" or state.get("open_phase") == phase:
        return
    for skipped in PHASES[:PHASES.index(phase)]:  # phases the policy skips are recorded, with the reason
        entry = state["phases"].get(skipped, {})
        if entry.get("status") == "skipped" and skipped not in state.setdefault("skips_traced", []):
            trace.emit(folder, "phase_start", phase=skipped)
            trace.emit(folder, "phase_end", phase=skipped, status="skipped", gate_result=entry.get("detail"))
            state["skips_traced"].append(skipped)
    if state.get("open_phase"):  # evidence of an earlier phase went missing: the open one is abandoned
        close_phase(folder, state, state["open_phase"], "failed", f"abandoned: {phase} must be redone first")
    trace.emit(folder, "phase_start", phase=phase)
    state["open_phase"] = phase
    save(folder, state)


def close_phase(folder: Path, state: dict, phase: str, status: str, gate_result: str) -> None:
    if state.get("open_phase") != phase:
        trace.emit(folder, "phase_start", phase=phase)  # keep the trace well-formed if it was never opened
    trace.emit(folder, "phase_end", phase=phase, status=status, gate_result=gate_result)
    state["open_phase"] = None


# ---------- commands ----------

def escalation_number(state: dict) -> int:
    """How many times this run has escalated so far."""
    return state.get("escalations", 0)


def resolved_up_to(folder: Path, state: dict) -> int:
    """Number of the last escalation a human resolved (0 = none). A file without `escalation:` means the first."""
    try:
        resolved = load_yaml(folder / "input" / "escalation_resolved.yaml")
    except InputError:
        return 0
    number = resolved.get("escalation", 1)
    return number if str(resolved.get("run_id")) == state["run_id"] and isinstance(number, int) else 0


def is_resolved(folder: Path, state: dict) -> bool:
    return resolved_up_to(folder, state) == max(escalation_number(state), 1)


def start(folder: Path) -> dict:
    state, policy = load(folder)
    if not state.get("run_id"):
        state["run_id"] = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    if state.get("status") == "escalated":
        if not is_resolved(folder, state):
            save(folder, state)
            return result(state, False, "escalated: waiting for a human (input/escalation_resolved.yaml with "
                                        f"run_id: {state['run_id']} and escalation: {max(escalation_number(state), 1)})")
        phase = state.pop("escalated_phase", None)
        if phase:
            state["phases"][phase].update(status="pending", attempts=0, detail="escalation resolved by a human")
        state["status"] = "running"
        trace.emit(folder, "resume", phase=phase, escalation=max(escalation_number(state), 1))
    refresh(folder, state, policy)
    save(folder, state)
    open_next(folder, state)
    return result(state, True, f"resume at {state['next_phase']}" if state["next_phase"] else "all phases done")


def done(folder: Path, phase: str) -> dict:
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")
    state, policy = load(folder)
    if not state.get("run_id"):
        return result(state, False, "run `pbimig state start` first")
    if state.get("status") == "escalated":
        return result(state, False, "the run is escalated: nothing passes until a human resolves it")
    refresh(folder, state, policy)
    reason = skipped_reason(phase, policy)
    current = state["next_phase"]
    if reason:
        outcome = result(state, False, reason)
    elif current is not None and PHASES.index(phase) > PHASES.index(current):
        outcome = result(state, False, f"phase {current} is not finished: phases pass in order, none is skipped")
    else:
        entry = state["phases"][phase]
        entry["attempts"] = entry.get("attempts", 0) + 1
        problems = evidence(folder, phase, policy)
        entry.update(status="failed" if problems else "passed", detail="; ".join(problems) or "evidence ok")
        refresh(folder, state, policy)
        must = bool(problems) and entry["attempts"] >= MAX_ATTEMPTS
        outcome = result(state, not problems, entry["detail"] + (" -> escalate now" if must else ""), must)
        close_phase(folder, state, phase, "failed" if problems else "passed", entry["detail"])
        save(folder, state)
        if not must:  # after a pass the next phase starts; after a failure, the retry
            open_next(folder, state)
        return log_outcome(phase, outcome)
    save(folder, state)
    return log_outcome(phase, outcome)


def log_outcome(phase: str, outcome: dict) -> dict:
    (log.info if outcome["ok"] else log.error)("state %s %s: %s", phase, "passed" if outcome["ok"] else "NOT passed",
                                               outcome["detail"])
    return outcome


def escalate(folder: Path, phase: str, reason: str = "see output/ESCALATION.md",
             needed: str = "see output/ESCALATION.md") -> dict:
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")
    state, policy = load(folder)
    if not (folder / "output" / "ESCALATION.md").is_file():
        return result(state, False, "write output/ESCALATION.md first (phase, what blocked, what is needed, what is done)")
    if state.get("open_phase"):
        close_phase(folder, state, state["open_phase"], "escalated", "see output/ESCALATION.md")
    trace.emit(folder, "escalate", phase=phase, reason=reason, needed_from_human=needed)
    state.update(status="escalated", escalated_phase=phase, escalations=escalation_number(state) + 1)
    state["phases"].setdefault(phase, {"attempts": 0}).update(status="escalated", detail="see output/ESCALATION.md")
    save(folder, state)
    log.error("state: run escalated at %s", phase)
    return result(state, True, f"escalated at {phase}: the run stops here")
