# scripts/

Helper scripts run by a human or by the eval harness.
- `new_migration.py`: creates `migrations/<report>/` from `runtime/`, `templates/` and the report inputs
  (PBIP, config, policy, optional golden CSVs, screenshots, Snowflake column list), never copying `.pbi/`
  caches or `.pbix` files, then runs the preflight. Exit code 0 = ready, 1 = preflight failed, 2 = not created.
