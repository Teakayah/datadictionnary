"""Warm process-local Dictionary storage before starting the Streamlit server."""
from __future__ import annotations

import logging
import sys
from importlib import import_module

from streamlit.web.cli import main as streamlit_main

from src.db.duckdb_adapter import warm_search_catalog
from src.db.write_behind import get_write_behind_runtime, write_behind_active
from src.platform_auth import browser_auth

logger = logging.getLogger(__name__)


def _prepare_ui() -> None:
    # Dictionary's app.py renders at module scope. Import page definitions
    # without executing the script, rendering widgets, or creating a session.
    for name in (
        "src.auth", "src.personalization", "src.pages.search",
        "src.pages.catalog", "src.pages.glossary", "src.ui.cards.discovery",
        "src.ui.cards.health", "src.ui.cards.pipelines", "src.ui.cards.admin",
    ):
        import_module(name)
    from platform_ui.icons import get_favicon_data_uri
    from src.ui.css import build_brand_theme_css, get_active_brand_profile

    get_favicon_data_uri()
    profile = get_active_brand_profile()
    for theme in ("light", "dark"):
        build_brand_theme_css(profile, theme)


def main() -> None:
    required = write_behind_active()
    try:
        warm_search_catalog(required=required)
        if required:
            runtime = get_write_behind_runtime()
            if runtime is None or not runtime.redis.ping():
                raise RuntimeError("Dictionary Redis is unavailable.")
            if runtime.snapshot.snapshot_path is None and not runtime.reload_snapshot_if_present():
                raise RuntimeError("Dictionary user snapshot is unavailable.")
            runtime.snapshot.query("SELECT 1")
    except Exception as exc:
        if required:
            raise RuntimeError("The Dictionary search catalog is not ready.") from exc
        logger.warning("Could not warm the Dictionary catalog (%s).", type(exc).__name__)
    browser_auth()
    _prepare_ui()
    streamlit_main(["run", "app.py", *sys.argv[1:]], prog_name="streamlit")


if __name__ == "__main__":
    main()
