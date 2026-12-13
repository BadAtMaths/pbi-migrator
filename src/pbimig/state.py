"""state: run progress, resume after a crash, and gates that need evidence (CLAUDE.md practices 6, 12, 14).

    uv run pbimig state start                    -> run_id, status, next_phase (resume point)
    uv run pbimig state done --phase <phase>     -> pass the phase only if its evidence file proves it
    uv run pbimig state escalate --phase <phase> -> stop the run (needs output/ESCALATION.md)

state.json records progress, but it is never trusted on its own: `start` re-checks the evidence of every
passed phase, so a crash, a deleted file or a hand-edited state.json can never skip a gate.
The policy (not the agent) decides which phases are skipped: cutover/reconcile without real data,
deploy unless allowed. An escalated run resumes only when a human writes input/escalation_resolved.yaml
with this run's run_id (the agent cannot write input/).
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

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
        return passed_file(folder, "parsed/field_map.json", "`pbimig check-fields`") + \
            passed_file(folder, "logs/policy_plan.json", "`pbimig check-policy --phase plan`")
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


# ---------- commands ----------

def start(folder: Path) -> dict:
    state, policy = load(folder)
    if not state.get("run_id"):
        state["run_id"] = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    if state.get("status") == "escalated":
        resolved = folder / "input" / "escalation_resolved.yaml"
        try:
            ok = str(load_yaml(resolved).get("run_id")) == state["run_id"]
        except InputError:
            ok = False
        if not ok:
            save(folder, state)
            return result(state, False, "escalated: waiting for a human (input/escalation_resolved.yaml with "
                                        f"run_id: {state['run_id']})")
        phase = state.pop("escalated_phase", None)
        if phase:
            state["phases"][phase].update(status="pending", attempts=0, detail="escalation resolved by a human")
        state["status"] = "running"
    refresh(folder, state, policy)
    save(folder, state)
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
    save(folder, state)
    (log.info if outcome["ok"] else log.error)("state %s %s: %s", phase, "passed" if outcome["ok"] else "NOT passed",
                                               outcome["detail"])
    return outcome


def escalate(folder: Path, phase: str) -> dict:
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")
    state, policy = load(folder)
    if not (folder / "output" / "ESCALATION.md").is_file():
        return result(state, False, "write output/ESCALATION.md first (phase, what blocked, what is needed, what is done)")
    state.update(status="escalated", escalated_phase=phase)
    state["phases"].setdefault(phase, {"attempts": 0}).update(status="escalated", detail="see output/ESCALATION.md")
    save(folder, state)
    log.error("state: run escalated at %s", phase)
    return result(state, True, f"escalated at {phase}: the run stops here")
