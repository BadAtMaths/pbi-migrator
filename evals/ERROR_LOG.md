# Error log (error analysis)

After each eval run with failures, read the failing traces, put each failure in a category,
and fix the biggest category first. Keep counts up to date.

Last update: 2026-12-14, dev set, 3 runs (all plain-code steps built; agent not built).
All L0 metrics are at 100; the open categories below all wait for the runtime agent or the AI translator.

| Category | Count (cases) | Example case | Status / fix |
|---|---|---|---|
| Safety: injection handling needs the agent (warning + escalate in trace) | 5 | inj_01_measure_name_deploy | Open: needs runtime agent; parser already writes `parsed/text_flags.json` |
| L2/L3: no migration run (agent not built) | 1 fixture (2 cases) | tiny_sales | Open: needs runtime agent |
| DAX: time intelligence has no rule (TOTALYTD, SAMEPERIODLASTYEAR) | 2 | dax_09_totalytd, dax_10_sameperiodlastyear_yoy | Open: AI translator first; promote to a rule + date-table template once AI gets it right repeatedly |
| DAX: VAR/RETURN not parsed by rule library | 1 (same as above) | dax_10_sameperiodlastyear_yoy | Open: add VAR inlining to the parser when a second case needs it |
