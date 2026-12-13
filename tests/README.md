# tests/

pytest tests (eval level L0). Run with `uv run pytest`.
- `test_<module>.py` for each module in `src/pbimig/`.
- `test_<grader>.py` for each grader in `evals/graders/` (graders must be tested too: a wrong grader gives wrong metrics).
- `test_dax_cases_valid.py` checks that every DAX dataset case's expected SQL really gives its expected rows.
