"""Warm process-local Dictionary storage before starting the Streamlit server."""
from __future__ import annotations

import logging
import sys

from streamlit.web.cli import main as streamlit_main

from src.db.duckdb_adapter import warm_search_catalog
from src.db.write_behind import write_behind_active

logger = logging.getLogger(__name__)


def main() -> None:
    required = write_behind_active()
    try:
        warm_search_catalog(required=required)
    except Exception as exc:
        if required:
            raise RuntimeError("The Dictionary search catalog is not ready.") from exc
        logger.warning("Could not warm the Dictionary catalog (%s).", type(exc).__name__)
    streamlit_main(["run", "app.py", *sys.argv[1:]], prog_name="streamlit")


if __name__ == "__main__":
    main()
