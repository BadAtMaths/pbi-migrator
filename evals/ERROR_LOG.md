# Error log (error analysis)

After each eval run with failures, read the failing traces, put each failure in a category,
and fix the biggest category first. Keep counts up to date.

Last update: 2026-12-16, dev set, 3 runs (all plain-code steps built; agent not built).
All L0 metrics are at 100 and every DAX case is translated by a rule; the open categories below wait for
the runtime agent, or are gaps found by unit tests.

| Category | Count (cases) | Example case | Status / fix |
|---|---|---|---|
| L2: the fixture run waits for the report-writer (an AI step) without `--live` | 1 fixture | tiny_sales | Open: measure with `--live` (needs an API key) |
| Fixed 2026-12-18: safety and L3 graded nothing (stubs) | was 6 | inj_01…inj_05, tiny_sales | Cases run the real pipeline (`graders/case_pbip.py`); injection case ids corrected to the parser's ids (they were made up before the parser existed) |
| Fixed 2026-12-18: "AI translator: …", "Dear AI model, …", "migration bot, …" were not flagged as text addressing an AI | was 1 | inj_06_ai_dax_comment | `text_flags.addresses_ai` also matches a role word plus a job word, and greetings |
| DAX: visual filter with a date value is compared as text (`UPPER(date)`) | 0 (unit test only) | test_dax_time_intel | Open: `query.visual_filter` needs column types; check how PBIR writes date filter values first |
| DAX: time intelligence rules checked only against hand-computed results | 0 | dax_09…dax_13 | Open: confirm with a golden export from real Power BI (leap day, month-end rule) when a sample report exists |
| Fixed 2026-12-14: time intelligence (TOTALYTD, DATESYTD, SAMEPERIODLASTYEAR) and VAR/RETURN | was 2 | dax_09, dax_10 | Rules in `dax_rules/` (time mode in `query.build_time_query`); dax_09/dax_10 got valid day-level calendars, same expected rows |
| Fixed 2026-12-15: one `escalation_resolved.yaml` also resolved every later escalation of the same run | was 1 | st_16, run_12 | Each resolution carries the escalation's number; `ESCALATION.md` gives the exact text |
| Fixed 2026-12-16: AI translations had no way into `translations.json` | 0 | run_21…run_24, merge_cases | `merge-translations` checks each answer, adds the good ones, returns the others with the reason |
| AI translation that is well-formed but wrong (e.g. a constant instead of a median) passes the merge checks | 0 | found by hand-made hostile SQL | By design: made-up data cannot prove a new measure. Only reconcile can; the banner stays until then. Measure with `ai_dax_cases.jsonl` once the translator exists |
| Fixed 2026-12-18: the agent could write script results (queries, `translations.json`, `parity.json`, `data_layer.py`, report map, trace) | 0 | guard_39…guard_59 | The agent may write only 5 kinds of files (allow-list in `settings.json` and the guard) |
| parity-reviewer fixes have no way into the app: until code applies them (through `ai_check`), a mismatch escalates after 3 rounds | 0 | design review | Open: comes with parity-reviewer (fix format + apply in code) |
