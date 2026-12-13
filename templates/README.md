# templates/

Files `pbimig build-pages` copies into each generated Streamlit app (`output/app/`), plus the chart mapping it reads.
Pages themselves are generated in code (`src/pbimig/build_pages.py`), not from a text template.

| File | What | Status |
|---|---|---|
| `data_layer.py` | The only place the app reads data. Pages call `query(name, selections)` (cached per viewer session, `scope="session"`). `MODE` switches synthetic (DuckDB over `synthetic/*.csv`) ↔ real (Snowflake); cutover changes `MODE` only. `RIGHTS_MODEL` (from policy): `caller` uses `st.connection("snowflake-callers-rights")`, `owner` the active session. | built |
| `helpers.py` | `render()`: fills the `{{param}}` slicer markers of generated SQL with bound values (`?`), `TRUE` when nothing is selected. `add_sources()`: real mode puts `real_sources.sql` (Power BI names → Snowflake objects, written by check-fields) in a `WITH` clause in front of a query | built |
| `helpers.py` (page blocks) | `show_banner` (parity banner until `parity.json` says verified), `metric`, `chart` (Altair bar/hbar/line/area/pie, query row order kept), `table`, `slicer` (multiselect, nothing picked = no filter), `not_migrated`, `fmt` | built |
| `visual_map.yaml` | PBIR visual type → chart kind, with status `partial` + reason where Streamlit differs; unknown types → table, `partial` | built |
| `snowflake.yml` | not a template: `pbimig deploy` writes it from `policy.yaml` + `migration_config.yaml` | built (in code) |

Generated SQL (`output/app/sql/*.sql`) is never run as is: it contains `{{name}}` markers.
`output/app/sql/queries.json` lists each query's parameters.
