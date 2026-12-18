"""policy.yaml: what the migration agent may do without a human (CLAUDE.md practice 11).

This module validates the file's structure. The phase gates (check-policy) are in policy_gates.py.
The format is documented in runtime/policy.example.yaml.
"""

from pbimig.yaml_rules import is_pct, is_sf_name, secret_keys, unknown_keys

DATA_MODES = ["code_only", "prototype_synthetic", "real"]  # lowest to highest
RIGHTS_MODELS = {"caller", "owner"}
TOP_KEYS = {"policy_version", "max_data_mode", "min_parse_coverage_pct", "min_reconcile_pass_rate_pct",
            "snowflake", "deploy", "external_sources_allowed"}
SNOWFLAKE_KEYS = {"connection", "account", "role", "read_tables"}
DEPLOY_KEYS = {"allowed", "database", "schema", "role", "query_warehouse", "compute_pool", "rights_model",
               "allow_overwrite", "usage_roles", "external_access_integrations"}


def mode_allows(policy: dict, mode: str) -> bool:
    """True if `mode` is at or below the policy's max_data_mode."""
    return DATA_MODES.index(mode) <= DATA_MODES.index(policy["max_data_mode"])


def validate_policy(policy: dict) -> list[str]:
    problems = unknown_keys(policy, TOP_KEYS, "policy")
    problems += [f"policy: '{k}' looks like a credential. Secrets belong in connections.toml or environment "
                 "variables, never in policy.yaml" for k in secret_keys(policy)]
    if policy.get("policy_version") != 1:
        problems.append("policy: policy_version must be 1")
    mode = policy.get("max_data_mode")
    if mode not in DATA_MODES:
        problems.append(f"policy: max_data_mode must be one of {DATA_MODES}")
    for key in ("min_parse_coverage_pct", "min_reconcile_pass_rate_pct"):
        if not is_pct(policy.get(key)):
            problems.append(f"policy: {key} must be a number from 0 to 100")
    external = policy.get("external_sources_allowed", [])
    if not isinstance(external, list) or not all(isinstance(s, str) for s in external):
        problems.append("policy: external_sources_allowed must be a list of source names")

    deploy = policy.get("deploy") or {}
    deploy_allowed = deploy.get("allowed") is True
    problems += check_snowflake(policy.get("snowflake"), required=mode == "real" or deploy_allowed)
    problems += check_deploy(deploy, mode)
    return problems


def check_snowflake(sf, required: bool) -> list[str]:
    if sf is None:
        return ["policy: snowflake section is required when max_data_mode is real or deploy is allowed"] \
            if required else []
    if not isinstance(sf, dict):
        return ["policy: snowflake must be a mapping"]
    problems = unknown_keys(sf, SNOWFLAKE_KEYS, "policy.snowflake")
    for key in ("connection", "account", "role"):
        if not isinstance(sf.get(key), str) or not sf.get(key):
            problems.append(f"policy.snowflake: {key} is required")
    tables = sf.get("read_tables", [])
    if not isinstance(tables, list) or not all(is_sf_name(t, 3) for t in tables):
        problems.append("policy.snowflake: read_tables must be a list of DATABASE.SCHEMA.TABLE names")
    elif required and not tables:
        problems.append("policy.snowflake: read_tables must list at least one table for real mode")
    return problems


def check_deploy(deploy, mode) -> list[str]:
    if not isinstance(deploy, dict):
        return ["policy: deploy must be a mapping"]
    problems = unknown_keys(deploy, DEPLOY_KEYS, "policy.deploy")
    if not isinstance(deploy.get("allowed", False), bool):
        problems.append("policy.deploy: allowed must be true or false")
    if not isinstance(deploy.get("allow_overwrite", False), bool):
        problems.append("policy.deploy: allow_overwrite must be true or false")
    if deploy.get("allowed") is not True:
        return problems
    # Deploying means the app reads real data, and parity can only be proven on real data.
    if mode != "real":
        problems.append("policy.deploy: allowed requires max_data_mode: real")
    if not is_sf_name(deploy.get("database"), 1) or not is_sf_name(deploy.get("schema"), 1):
        problems.append("policy.deploy: database and schema are required (plain Snowflake names)")
    if not is_sf_name(deploy.get("role"), 1) or not is_sf_name(deploy.get("query_warehouse"), 1):
        problems.append("policy.deploy: role (creates the app) and query_warehouse (runs it) are required")
    if deploy.get("rights_model") == "caller" and not is_sf_name(deploy.get("compute_pool"), 1):
        problems.append("policy.deploy: compute_pool is required for caller's rights (container runtime)")
    if deploy.get("rights_model") not in RIGHTS_MODELS:
        problems.append(f"policy.deploy: rights_model must be one of {sorted(RIGHTS_MODELS)}")
    roles = deploy.get("usage_roles")
    if not isinstance(roles, list) or not roles or not all(is_sf_name(r, 1) for r in roles):
        problems.append("policy.deploy: usage_roles must list at least one role")
    access = deploy.get("external_access_integrations", [])
    if not isinstance(access, list) or not all(is_sf_name(a, 1) for a in access):
        problems.append("policy.deploy: external_access_integrations must be a list of integration names")
    return problems
