"""check-policy: the automatic gates that replace human approvals (CLAUDE.md practices 11, 14, 20, 25, 29).

    uv run pbimig check-policy --phase plan|cutover|deploy [--folder .]

Each phase runs its own checks AND every earlier phase's checks: an approval never carries over.
    plan     inputs valid; RLS + owner's rights refused; no DirectQuery/composite model; every non-Snowflake
             source mapped or allowed; config ids (critical KPIs, golden visuals, scope pages) exist
    cutover  + policy allows real data; check-fields passed with metadata read from Snowflake; every table in
             policy read_tables; no required item blocked (critical KPIs and the visuals that show them)
    deploy   + deploy allowed; reconciliation passed (output/reconciliation.json)
Writes logs/policy_<phase>.json. Exit code 0 = passed, 1 = a check failed: the agent escalates, never works around it.
"""

import json
import logging
from pathlib import Path

from pbimig.migration_config import validate_config
from pbimig.policy import validate_policy
from pbimig.yaml_rules import InputError, load_yaml

log = logging.getLogger(__name__)
PHASES = ["plan", "cutover", "deploy"]
PARSED = ["model.json", "report.json", "dependencies.json"]


def check(check_id: str, problems: list[str], ok_detail: str = "ok") -> dict:
    return {"id": check_id, "passed": not problems, "detail": "; ".join(problems) if problems else ok_detail}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def load_inputs(folder: Path) -> tuple[dict | None, list[str]]:
    problems = [f"parsed/{n} missing (run `pbimig parse`)" for n in PARSED if not (folder / "parsed" / n).is_file()]
    try:
        policy, config = load_yaml(folder / "policy.yaml"), load_yaml(folder / "input" / "migration_config.yaml")
    except InputError as exc:
        return None, problems + [str(exc)]
    problems += validate_policy(policy) + validate_config(config)
    if problems:
        return None, problems
    ctx = {"policy": policy, "config": config, "folder": folder}
    ctx.update({n[:-5]: read_json(folder / "parsed" / n) for n in PARSED})
    return ctx, []


# ---------- plan ----------

def check_rls_rights(ctx: dict) -> dict:
    rights = (ctx["policy"].get("deploy") or {}).get("rights_model")
    if ctx["model"]["summary"].get("has_rls") and rights == "owner":
        return check("rls_rights", ["the report has RLS but policy deploy.rights_model is owner: every viewer would "
                                    "see the owner's data. Use caller's rights"])
    return check("rls_rights", [])


def check_model_storage(ctx: dict) -> dict:
    summary = ctx["model"]["summary"]
    problems = [f"{label} models are blocked by default: a human must decide how to migrate them"
                for flag, label in (("has_directquery", "DirectQuery"), ("is_composite", "composite")) if summary.get(flag)]
    return check("model_storage", problems)


def check_sources(ctx: dict) -> dict:
    mapped = set(ctx["config"].get("source_mapping", {}))
    allowed = set(ctx["policy"].get("external_sources_allowed", []))
    problems = []
    for table in ctx["model"]["tables"]:
        for part in table.get("partitions", []):
            m = part.get("m") or {}
            other = sorted(set(m.get("connectors", [])) - {"snowflake"})
            if m.get("inline_data"):
                other.append("inline data")
            if f"table:{table['name']}" in mapped:
                continue
            not_allowed = [c for c in other if c not in allowed]
            if not_allowed or (not other and not m.get("snowflake_object") and m.get("connectors")):
                problems.append(f"table {table['name']}: source {not_allowed or m.get('connectors')} is not Snowflake; "
                                "map it in migration_config.yaml source_mapping or allow it in policy")
    return check("sources", sorted(set(problems)))


def check_config_ids(ctx: dict) -> dict:
    measures = {m["id"] for t in ctx["model"]["tables"] for m in t["measures"]}
    visuals = {v["id"] for v in ctx["report"]["visuals"]}
    pages = {p["name"] for p in ctx["report"]["pages"]} | {p.get("display_name") for p in ctx["report"]["pages"]}
    config = ctx["config"]
    problems = [f"critical KPI {k} is not in the report" for k in config.get("critical_kpis", [])
                if k not in measures | visuals]
    problems += [f"golden file {g['file']}: visual {g['visual']} is not in the report"
                 for g in config.get("golden", []) if g["visual"] not in visuals]
    scope = config["scope"]["pages"]
    if scope != "all":
        problems += [f"scope page '{p}' is not in the report" for p in scope if p not in pages]
    return check("config_ids", problems)


# ---------- cutover ----------

def check_data_mode(ctx: dict) -> dict:
    mode = ctx["policy"]["max_data_mode"]
    return check("data_mode", [] if mode == "real" else [f"policy max_data_mode is {mode}: real data is not allowed"])


def check_field_check(ctx: dict) -> dict:
    field_map = read_json(ctx["folder"] / "parsed" / "field_map.json")
    if field_map is None:
        return check("field_check", ["parsed/field_map.json missing (run `pbimig check-fields`)"])
    problems = [] if field_map.get("passed") else ["check-fields did not pass"]
    if field_map.get("metadata_source") != "snowflake":
        problems.append("check-fields must run again in real mode, with metadata read from Snowflake")
    return check("field_check", problems)


def check_read_tables(ctx: dict) -> dict:
    field_map = read_json(ctx["folder"] / "parsed" / "field_map.json") or {"tables": {}}
    allowed = {t.upper() for t in (ctx["policy"].get("snowflake") or {}).get("read_tables", [])}
    used = sorted({t["snowflake"] for t in field_map["tables"].values() if t.get("snowflake")})
    return check("read_tables", [f"{t} is not in policy snowflake.read_tables" for t in used if t not in allowed])


def required_items(ctx: dict) -> set:
    """What the critical KPIs NEED: the KPIs, the measures they are built from, and the visuals that show a KPI.

    A measure built ON a KPI (Margin % = Profit / Total Sales) is not required by it.
    """
    critical = set(ctx["config"].get("critical_kpis", []))
    items = ctx["dependencies"]["items"]
    needed, todo = set(critical), list(critical)
    while todo:
        for m in items.get(todo.pop(), {}).get("measures", []):
            if m not in needed:
                needed.add(m)
                todo.append(m)
    shows_kpi = {v for v, i in items.items() if v.startswith("visual:") and set(i.get("measures", [])) & critical}
    return needed | shows_kpi


def item_statuses(folder: Path) -> dict | None:
    """{id: status} from output/report_map.json when the agent wrote it, else from translate-rules."""
    report_map = read_json(folder / "output" / "report_map.json")
    if report_map is not None:
        entries = report_map if isinstance(report_map, list) else report_map.get("entries", [])
        return {e["id"]: e["status"] for e in entries}
    translations = read_json(folder / "output" / "translations.json")
    if translations is None:
        return None
    statuses = {v["id"]: v["status"] for v in translations["visuals"]}
    statuses.update({m: s["status"] for m, s in translations["measures"].items()})
    return statuses


def check_blocked_required(ctx: dict) -> dict:
    statuses = item_statuses(ctx["folder"])
    if statuses is None:
        return check("blocked_required", ["no item statuses yet (run `pbimig translate-rules`)"])
    blocked = sorted(i for i in required_items(ctx) if statuses.get(i) == "blocked")
    return check("blocked_required", [f"required item {i} is blocked" for i in blocked])


# ---------- deploy ----------

def check_deploy_allowed(ctx: dict) -> dict:
    allowed = (ctx["policy"].get("deploy") or {}).get("allowed") is True
    return check("deploy_allowed", [] if allowed else ["policy deploy.allowed is not true"])


def check_reconciliation(ctx: dict) -> dict:
    result = read_json(ctx["folder"] / "output" / "reconciliation.json")
    if result is None:
        return check("reconciliation", ["reconciliation has not run (output/reconciliation.json missing)"])
    return check("reconciliation", [] if result.get("passed") is True else ["reconciliation did not pass"])


GATES = {
    "plan": [check_rls_rights, check_model_storage, check_sources, check_config_ids],
    "cutover": [check_data_mode, check_field_check, check_read_tables, check_blocked_required],
    "deploy": [check_deploy_allowed, check_reconciliation],
}


def check_policy(folder: Path, phase: str) -> dict:
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")
    ctx, problems = load_inputs(folder)
    if ctx is None:
        checks = [check("inputs", problems)]
    else:
        checks = [check("inputs", [])]
        for p in PHASES[: PHASES.index(phase) + 1]:  # this phase and every earlier one
            checks += [gate(ctx) for gate in GATES[p]]
    result = {"phase": phase, "checks": checks, "passed": all(c["passed"] for c in checks)}
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / f"policy_{phase}.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                                          encoding="utf-8", newline="\n")
    for c in checks:
        (log.info if c["passed"] else log.error)("check-policy %s %-16s %s: %s", phase, c["id"],
                                                 "passed" if c["passed"] else "FAILED", c["detail"])
    return result
