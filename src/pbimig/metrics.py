"""metrics: the numbers every run produces (CLAUDE.md "Metrics"), computed from the run's own files.

    uv run pbimig metrics [--folder .]   ->  output/metrics.json

Never from the agent's summary: each metric comes from the file that proves it. A metric whose file does not
exist yet (a run that stopped early) is null, not zero, so "not measured" never looks like "measured as 0".
    parsed/parse_summary.json   parse_coverage_pct
    output/report_map.json      status_mix, rule_share_pct (measures translated by rule vs AI)
    output/reconciliation.json  reconcile_passed, reconcile_pass_rate_pct, critical_pass_rate_pct
    logs/trace.jsonl            run_id, last_phase, duration_s, scripts, delegations, warnings, escalations,
                                fix_rounds, auto_resolution_pct (failures of fix round 1 fixed by the end)
    logs/deploy.json            deploy_status
    logs/usage.json             usage (tokens, cost), written by whatever launched the headless run
"""

import json
import logging
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
STATUSES = ["implemented", "partial", "blocked", "out_of_scope"]


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except json.JSONDecodeError:
        log.warning("metrics: %s is not valid JSON, ignored", path.as_posix())
        return None


def read_trace(path: Path) -> tuple[list[dict], int]:
    """(events, number of unreadable lines)."""
    if not path.is_file():
        return [], 0
    events, bad = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = None
        if isinstance(event, dict):
            events.append(event)
        else:
            bad += 1
    return events, bad


def pct(part: int, whole: int):
    return round(100.0 * part / whole, 1) if whole else None


def status_metrics(report_map) -> dict:
    if not isinstance(report_map, list):
        return {"status_mix": None, "rule_share_pct": None}
    mix = {s: sum(1 for e in report_map if e.get("status") == s) for s in STATUSES}
    measures = [e.get("translated_by") for e in report_map if str(e.get("id", "")).startswith("measure:")]
    translated = [t for t in measures if t in ("rule", "ai")]
    return {"status_mix": {**mix, "total": len(report_map)},
            "rule_share_pct": pct(translated.count("rule"), len(translated))}


def reconcile_metrics(rec, fix_rounds: list[dict]) -> dict:
    out = {"reconcile_passed": None, "reconcile_pass_rate_pct": None, "critical_pass_rate_pct": None}
    if isinstance(rec, dict):
        out.update(reconcile_passed=rec.get("passed"), reconcile_pass_rate_pct=rec.get("pass_rate_pct"),
                   critical_pass_rate_pct=rec.get("critical_pass_rate_pct"))
    rounds = sorted(fix_rounds, key=lambda e: e.get("round", 0))
    out["fix_rounds"] = max((e.get("round", 0) for e in rounds), default=0)
    if not rounds:
        out["auto_resolution_pct"] = None  # nothing failed, nothing to resolve
        return out
    first = set(rounds[0].get("failing_visuals", []))
    if isinstance(rec, dict) and "comparisons" in rec:
        still = {c.get("visual") for c in rec["comparisons"] if c.get("status") != "pass"}
    else:
        still = set(rounds[-1].get("failing_visuals", []))
    out["auto_resolution_pct"] = pct(len(first - still), len(first))
    return out


def trace_metrics(events: list[dict]) -> dict:
    def of(kind):
        return [e for e in events if e.get("event") == kind]
    delegations: dict = {}
    for e in of("delegate"):
        delegations[e.get("agent")] = delegations.get(e.get("agent"), 0) + 1
    times = []
    for e in events:
        try:
            times.append(datetime.fromisoformat(str(e.get("ts", "")).replace("Z", "+00:00")))
        except ValueError:
            pass
    starts = of("phase_start")
    return {"run_id": next((e["run_id"] for e in events if e.get("run_id")), None),
            "last_phase": starts[-1].get("phase") if starts else None,
            "duration_s": int((max(times) - min(times)).total_seconds()) if times else None,
            "scripts": len(of("script")),
            "script_failures": sum(1 for e in of("script") if e.get("exit_code") != 0),
            "delegations": dict(sorted(delegations.items())),
            "delegation_failures": sum(1 for e in of("delegate") if e.get("result") != "ok"),
            "warnings": len(of("warning")),
            "escalations": len(of("escalate"))}


def compute_metrics(folder: Path) -> dict:
    events, bad_lines = read_trace(folder / "logs" / "trace.jsonl")
    summary = read_json(folder / "parsed" / "parse_summary.json") or {}
    deploy = read_json(folder / "logs" / "deploy.json") or {}
    metrics = {"parse_coverage_pct": summary.get("coverage_pct"),
               **status_metrics(read_json(folder / "output" / "report_map.json")),
               **reconcile_metrics(read_json(folder / "output" / "reconciliation.json"),
                                   [e for e in events if e.get("event") == "fix_round"]),
               **trace_metrics(events),
               "trace_bad_lines": bad_lines,
               "deploy_status": deploy.get("status"),
               "usage": read_json(folder / "logs" / "usage.json"),
               "human_minutes": None}  # recorded by the human who handles an escalation, not by the tool
    if metrics["run_id"] is None:
        metrics["run_id"] = (read_json(folder / "state.json") or {}).get("run_id")
    metrics["escalated"] = (folder / "output" / "ESCALATION.md").is_file() or metrics["escalations"] > 0
    return metrics


def run_metrics(folder: Path) -> dict:
    metrics = compute_metrics(folder)
    out = folder / "output" / "metrics.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    log.info("metrics: %s", {k: metrics[k] for k in ("status_mix", "reconcile_passed", "escalated", "last_phase")})
    return metrics
