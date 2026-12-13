# templates/

Files copied into each generated Streamlit app (`output/app/`).

| File | What | Status |
|---|---|---|
| `data_layer.py` | The only place the app reads data. `run_query(name, selections)`; `MODE` switches synthetic (DuckDB over `synthetic/*.csv`) ↔ real (Snowpark). Cutover changes `MODE` only. | built |
| `helpers.py` | `render()`: fills the `{{param}}` slicer markers of generated SQL with bound values (`?`), `TRUE` when nothing is selected. `add_sources()`: real mode puts `real_sources.sql` (Power BI names → Snowflake objects, written by check-fields) in a `WITH` clause in front of a query | built (charts, formats, caching to come) |
| page template, `visual_map.yaml`, `snowflake.yml` template | see CLAUDE.md | not built |

Generated SQL (`output/app/sql/*.sql`) is never run as is: it contains `{{name}}` markers.
`output/app/sql/queries.json` lists each query's parameters.
