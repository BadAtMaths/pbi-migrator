# tests/

pytest tests (eval level L0). Run with `uv run pytest` (about 340 tests, ~25 s).
- `test_<module>.py` for each module in `src/pbimig/` (parser, DAX rules, translate, check-fields, policy gates,
  preflight, synth-data, build-pages, reconcile, deploy, metrics, state, run).
- `test_templates.py` and `test_build_pages.py` cover the app templates; generated apps run in Streamlit's AppTest.
- `test_<grader>.py` for graders in `evals/graders/` (a wrong grader gives wrong metrics). Scenario datasets
  (guard, policy, deploy, metrics, state, run) are also run case by case from their test files.
- `test_dax_cases_valid.py` checks that every DAX dataset case's expected SQL really gives its expected rows.
