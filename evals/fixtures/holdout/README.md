# holdout fixtures

End-to-end fixtures we **never look at while tuning**. Run only before a release:
`uv run evals/run_evals.py --set holdout --level all`. If results are much worse than on `dev`,
the tool is overfitting to the dev fixtures. Empty for now.
