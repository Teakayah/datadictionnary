"""Streamlit component for editing a catalog query and choosing a table."""

from pathlib import Path
from weakref import WeakKeyDictionary

import streamlit as st

from src.i18n import t

_COMPONENTS: WeakKeyDictionary = WeakKeyDictionary()
_HTML = """
<div class="dd-catalog-search">
    <input id="dd-catalog-search" type="text" role="combobox" aria-autocomplete="list"
           aria-expanded="false" aria-controls="dd-catalog-suggestions"
           autocomplete="off" spellcheck="false" />
    <button class="dd-catalog-search-clear" type="button" hidden>×</button>
    <ul id="dd-catalog-suggestions" role="listbox" hidden></ul>
</div>
"""


def _renderers():
    manager = st.components.v2.get_bidi_component_manager()
    renderers = _COMPONENTS.get(manager)
    if renderers is None:
        renderers = (
            st.components.v2.component(
                "dd_search_autocomplete",
                html=_HTML,
                js=Path(__file__).with_suffix(".js").read_text(encoding="utf-8"),
                isolate_styles=False,
            ),
            st.components.v2.component(
                "dd_search_suggestions",
                js=Path(__file__).with_name("search_suggestions.js").read_text(encoding="utf-8"),
                isolate_styles=False,
            ),
        )
        _COMPONENTS[manager] = renderers
    return renderers


def render_autocomplete(key: str, value: str, suggestions_key: str, request_id: int | None) -> None:
    renderer, _ = _renderers()
    renderer(
        key=key,
        data={
            "value": value,
            "requestId": request_id,
            "scope": suggestions_key,
            "label": t("common.search"),
            "placeholder": t("search.placeholder"),
            "clearLabel": t("search.clear_query"),
        },
        on_request_change=lambda: None,
    )


def render_suggestion_transport(key: str, request_id: int | None, suggestions: list[dict[str, str]]) -> None:
    _, renderer = _renderers()
    renderer(
        key=key,
        data={"scope": key, "requestId": request_id, "suggestions": suggestions},
        on_request_change=lambda: None,
    )


def autocomplete_request(key: str) -> tuple[str, str, int | None]:
    """Read the current transient browser event before preparing the component data."""
    request = st.session_state.get(key, {}).get("request")
    if not isinstance(request, dict):
        return "", "", None
    action, value, request_id = request.get("action"), request.get("value"), request.get("id")
    if action not in ("suggest", "submit", "select") or not isinstance(value, str):
        return "", "", None
    return action, value.strip(), request_id if type(request_id) is int else None
