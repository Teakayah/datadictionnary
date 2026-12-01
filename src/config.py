"""Configuration constants for the Data Dictionary application.

This module owns all environment-variable reads and compile-time constants.
No other module should call os.getenv() for these values — import from here.
Only stdlib (os) is imported so this module is safe to import in the test
environment where databricks, msal, and dotenv are stubbed.
"""
from __future__ import annotations
import os

# ── Entra ID / MSAL OAuth ────────────────────────────────────────────────────
TENANT_ID     = os.getenv("TENANT_ID")
CLIENT_ID     = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
AUTHORITY     = f"https://login.microsoftonline.com/{TENANT_ID}"
REDIRECT_URI  = os.getenv("REDIRECT_URI")
# User.Read is required by src.auth_graph.fetch_member_groups,
# which is called when the ID token has a groups overage (>~150 groups).
# Without this scope, users in many groups would see zero tables.
SCOPE         = ["User.Read", "email"]

# ── Unity Catalog cache location ─────────────────────────────────────────────
CATALOG_CACHE = "data_governance"
SCHEMA_CACHE  = "dictionary_cache"

# ── Data validation ───────────────────────────────────────────────────────────
MAX_BUSINESS_NAME_LEN = 255   # column business name — short label
MAX_DEFINITION_LEN    = 2000  # column/table definition — paragraph-length

# ── DuckDB local cache ────────────────────────────────────────────────────────
DUCKDB_PATH = os.getenv("DUCKDB_PATH", "")
# User data (comments, overrides, audit) lives in a separate persistent file
# that is never swapped by the nightly sync job.
_DEFAULT_USER_DATA_PATH = (
    DUCKDB_PATH.replace(".duckdb", "_user_data.duckdb")
    if ".duckdb" in DUCKDB_PATH
    else DUCKDB_PATH + "_user_data.duckdb"
) if DUCKDB_PATH else ""
USER_DATA_PATH = os.getenv("DUCKDB_USER_DATA_PATH") or _DEFAULT_USER_DATA_PATH

# ── Mutable user_data storage backend (DuckDB vs PostgreSQL HA) ──────────────
USER_DATA_BACKEND = os.getenv("USER_DATA_BACKEND", "duckdb").strip().lower()
POSTGRES_DSN = os.getenv("POSTGRES_DSN", "")


def get_user_data_backend() -> str:
    """Return the active mutable user_data backend ('duckdb' or 'postgres')."""
    backend = os.getenv("USER_DATA_BACKEND", USER_DATA_BACKEND).strip().lower() or "duckdb"
    if backend not in ("duckdb", "postgres"):
        raise ValueError(f"Unsupported USER_DATA_BACKEND: {backend!r} (expected 'duckdb' or 'postgres')")
    return backend


def get_postgres_dsn() -> str:
    """Return the PostgreSQL connection DSN from environment."""
    return os.getenv("POSTGRES_DSN", POSTGRES_DSN).strip()

# ── Pipelines feature gate ───────────────────────────────────────────────────
# Disabled by default: the Pipelines tab needs 3 service-principal credentials
# that a baseline deploy shouldn't require. Read at call time so tests can
# flip it with monkeypatch.setenv.
def pipelines_enabled() -> bool:
    """Return True if the pipelines feature is enabled via environment variables.

    Reads the ENABLE_PIPELINES environment variable.

    Returns:
        bool: True if pipelines are enabled, False otherwise.
    """
    return os.getenv("ENABLE_PIPELINES", "false").lower() == "true"


# ── Pipeline execution service principal ─────────────────────────────────────
PIPELINE_SP_TENANT_ID     = os.getenv("PIPELINE_SP_TENANT_ID", "")
PIPELINE_SP_CLIENT_ID     = os.getenv("PIPELINE_SP_CLIENT_ID", "")
PIPELINE_SP_CLIENT_SECRET = os.getenv("PIPELINE_SP_CLIENT_SECRET", "")
DATABRICKS_HOST_URL       = os.getenv("DATABRICKS_HOST", "")

# ── Mock auth department default ─────────────────────────────────────────────
# ENABLE_MOCK_AUTH, ENVIRONMENT, and DEMO_DATA are intentionally NOT defined
# here. They are read inline via os.getenv() in app.py so that test suites
# can temporarily override them per-test without hitting the module-level cache.
MOCK_DEPT = os.getenv("MOCK_DEPT", "Finance")

# ── Semantic Search ──────────────────────────────────────────────────────────
ENABLE_SEMANTIC_SEARCH = os.getenv("ENABLE_SEMANTIC_SEARCH", "false").lower() == "true"
DATABRICKS_EMBEDDING_ENDPOINT = os.getenv("DATABRICKS_EMBEDDING_ENDPOINT", "")

# ── Business friendly-name source (Unity Catalog) ────────────────────────────
# Read on every sync, written to with admin approval. Table + column names are
# configurable so the source can move or be renamed without a code change.
BUSINESS_NAMES_TABLE         = os.getenv("BUSINESS_NAMES_TABLE", "governance.dictionary.business_names")
BUSINESS_NAMES_COL_FULL_NAME = os.getenv("BUSINESS_NAMES_COL_FULL_NAME", "full_name")
BUSINESS_NAMES_COL_NAME_EN   = os.getenv("BUSINESS_NAMES_COL_NAME_EN", "friendly_name_eng")
BUSINESS_NAMES_COL_NAME_FR   = os.getenv("BUSINESS_NAMES_COL_NAME_FR", "friendly_name_fr")
BUSINESS_NAMES_COL_DEF_EN    = os.getenv("BUSINESS_NAMES_COL_DEF_EN", "field_definition_eng")
BUSINESS_NAMES_COL_DEF_FR    = os.getenv("BUSINESS_NAMES_COL_DEF_FR", "field_definition_fr")

# ── API / MCP server ─────────────────────────────────────────────────────────

def is_demo_mode() -> bool:
    """Return True if demo mode is enabled via environment variable."""
    return os.getenv("DEMO_DATA", "false").lower() == "true"
