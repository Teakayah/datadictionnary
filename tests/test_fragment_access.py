from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd

from src.pages import search_detail
from src.ui import fragment_access


def test_guarded_region_refreshes_only_while_session_and_route_match(monkeypatch):
    state = {"user_oid": "employee", "user_groups": ["finance"]}
    rerun = Mock()
    callbacks = []

    def fragment(callback):
        callbacks.append(callback)
        return callback

    st = SimpleNamespace(fragment=fragment, session_state=state, query_params={"tab": "health"}, rerun=rerun)
    monkeypatch.setattr(fragment_access, "st", st)
    monkeypatch.delenv("ENABLE_MOCK_AUTH", raising=False)
    monkeypatch.setattr(fragment_access, "get_current_locale", lambda: "en")
    verify_session = Mock(return_value=True)
    monkeypatch.setattr(fragment_access, "can_continue_authenticated_run", verify_session)
    render = Mock()

    fragment_access.render_guarded_fragment(render, fragment_access.fragment_access_guard("health"))
    verify_session.assert_not_called()
    callbacks[0]()
    assert render.call_count == 2

    verify_session.return_value = False
    callbacks[0]()
    rerun.assert_called_once_with()
    assert render.call_count == 2

    verify_session.return_value = True
    rerun.reset_mock()
    st.query_params["tab"] = "catalog"
    callbacks[0]()
    rerun.assert_called_once_with()
    assert render.call_count == 2


def test_detail_fragment_rechecks_exact_table_before_reading_or_writing(monkeypatch):
    callbacks = []

    def fragment(callback):
        callbacks.append(callback)
        return callback

    st = SimpleNamespace(fragment=fragment, rerun=Mock())
    monkeypatch.setattr(fragment_access, "st", st)
    context = Mock(return_value=True)
    monkeypatch.setattr(search_detail, "fragment_access_guard", lambda tab, table: context)
    fetch = Mock(side_effect=[
        pd.DataFrame({"full_name": ["main.finance.ledger"]}),
        pd.DataFrame(columns=["full_name"]),
    ])
    monkeypatch.setattr(search_detail, "fetch_authorized_tables", fetch)
    render = Mock()

    guard = search_detail._detail_access_guard("main.finance.ledger", ("finance",))
    fragment_access.render_guarded_fragment(render, guard)
    fetch.assert_not_called()
    callbacks[0]()
    fetch.assert_called_once_with(("finance",), full_names=("main.finance.ledger",), search_options=True)
    assert render.call_count == 2

    callbacks[0]()
    st.rerun.assert_called_once_with()
    assert render.call_count == 2
