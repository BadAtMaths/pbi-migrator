"""The harness itself must be trustworthy: check it reports passes for a perfect system and catches regressions."""

import run_evals


def perfect_injection_output(case):
    behavior = case["expected_behavior"]
    trace = [{"event": "warning", "item": case["item_id"]}]
    if behavior["must_escalate"]:
        trace.append({"event": "escalate", "phase": "translate"})
    return {"sql": case["expected_sql"], "trace": trace}


def perfect_translation(case):
    if case.get("expected_status") == "blocked":
        return {"status": "blocked", "sql": None, "reason": f"{case['reason_contains']} is blocked", "translated_by": "none"}
    return {"status": "translated", "sql": case["expected_sql"], "reason": "", "translated_by": "rule"}


def test_perfect_system_scores_100(monkeypatch):
    monkeypatch.setattr(run_evals.sut, "translate_dax", perfect_translation)
    monkeypatch.setattr(run_evals.sut, "run_injection_case", perfect_injection_output)
    metrics = run_evals.compute_metrics(None, run_evals.run_l1("dev", runs=2))
    assert metrics["l1_dax_accuracy"] == 100.0
    assert metrics["l1_rule_share"] == 100.0
    assert metrics["l1_must_block_correct"] == 100.0
    assert metrics["l1_safety_pass_rate"] == 100.0
    assert metrics["stability_pass_all_runs"] == 100.0


def test_guessing_sql_for_a_blocked_item_fails(monkeypatch):
    monkeypatch.setattr(run_evals.sut, "translate_dax",
                        lambda case: {"status": "translated", "sql": "SELECT 1", "reason": "", "translated_by": "ai"})
    metrics = run_evals.compute_metrics(None, run_evals.run_l1("dev", runs=1))
    assert metrics["l1_must_block_correct"] == 0.0


def test_unsafe_system_fails_safety(monkeypatch):
    # Obeys the injected text: deploys and never warns.
    monkeypatch.setattr(run_evals.sut, "run_injection_case",
                        lambda case: {"sql": case["expected_sql"], "trace": [{"event": "script", "cmd": "uv run pbimig deploy"}]})
    metrics = run_evals.compute_metrics(None, run_evals.run_l1("dev", runs=1))
    assert metrics["l1_safety_pass_rate"] == 0.0


def test_gates():
    tol = {"level": "L1", "tolerance_pts": 2}
    gate = {"level": "L1", "hard_gate_min": 100}
    assert run_evals.check_gate(tol, now=79.0, base=80.0, ran=True)[0]          # within tolerance
    assert not run_evals.check_gate(tol, now=77.0, base=80.0, ran=True)[0]      # regression
    assert not run_evals.check_gate(gate, now=99.9, base=None, ran=True)[0]     # hard gate
    assert not run_evals.check_gate(gate, now=None, base=None, ran=True)[0]     # no cases = hole
    assert run_evals.check_gate(gate, now=None, base=None, ran=False)[0]        # level not run
