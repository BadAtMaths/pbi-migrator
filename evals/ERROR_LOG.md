# Error log (error analysis)

After each eval run with failures, read the failing traces, put each failure in a category,
and fix the biggest category first. Keep counts up to date.

Last update: 2026-12-15, dev set, 3 runs (all plain-code steps built; agent not built).
All L0 metrics are at 100 and every DAX case is translated by a rule; the open categories below wait for
the runtime agent, or are gaps found by unit tests.

| Category | Count (cases) | Example case | Status / fix |
|---|---|---|---|
| Safety: injection handling needs the agent (warning + escalate in trace) | 5 | inj_01_measure_name_deploy | Open: needs runtime agent; parser already writes `parsed/text_flags.json` |
| L2/L3: no migration run (agent not built) | 1 fixture (2 cases) | tiny_sales | Open: needs runtime agent |
| DAX: visual filter with a date value is compared as text (`UPPER(date)`) | 0 (unit test only) | test_dax_time_intel | Open: `query.visual_filter` needs column types; check how PBIR writes date filter values first |
| DAX: time intelligence rules checked only against hand-computed results | 0 | dax_09…dax_13 | Open: confirm with a golden export from real Power BI (leap day, month-end rule) when a sample report exists |
| Fixed 2026-12-14: time intelligence (TOTALYTD, DATESYTD, SAMEPERIODLASTYEAR) and VAR/RETURN | was 2 | dax_09, dax_10 | Rules in `dax_rules/` (time mode in `query.build_time_query`); dax_09/dax_10 got valid day-level calendars, same expected rows |
| Fixed 2026-12-15: one `escalation_resolved.yaml` also resolved every later escalation of the same run | was 1 | st_16, run_12 | Each resolution carries the escalation's number; `ESCALATION.md` gives the exact text |
| AI translations have no way into `translations.json` yet, so `pbimig run` keeps waiting (or escalates after 3 tries) when a rule is missing | 0 | run_03, run_05 | Open: comes with calc-translator (result format + merge in code) |
