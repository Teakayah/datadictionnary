import json
from unittest.mock import MagicMock, patch

import pandas as pd
from streamlit.testing.v1 import AppTest

# --- Unit Tests (Mocks) ---

def test_render_table_metadata_editor_unit():
    # We need to mock st.dialog before importing the module for unit testing
    # to avoid needing a Streamlit context.
    def noop_dialog(*args, **kwargs):
        return lambda f: f

    with patch("streamlit.dialog", new=noop_dialog):
        import sys
        if "src.ui.cards.detail" in sys.modules:
            del sys.modules["src.ui.cards.detail"]
        from src.ui.cards.detail import render_table_metadata_editor

    with patch("src.ui.cards.detail.st") as mock_st, \
         patch("src.ui.cards.detail.save_table_metadata") as mock_save:

        mock_st.text_area.return_value = "new desc"
        mock_st.text_input.return_value = "new@example.com"

        c1, c2 = MagicMock(), MagicMock()
        mock_st.columns.return_value = [c1, c2]

        def mock_button(*args, **kwargs):
            return kwargs.get("label") == "Save" or (args and args[0] == "Save")

        mock_st.button.side_effect = mock_button
        c1.__enter__.return_value = MagicMock()

        render_table_metadata_editor("cat.sch.tbl", "old desc", "old@example.com")
        mock_save.assert_called_with("cat.sch.tbl", description="new desc", steward_email="new@example.com")

def test_render_data_sample_unauthorized_unit():
    def noop_dialog(*args, **kwargs):
        return lambda f: f

    with patch("streamlit.dialog", new=noop_dialog):
        import sys
        if "src.ui.cards.detail" in sys.modules:
            del sys.modules["src.ui.cards.detail"]
        from src.ui.cards.detail import render_data_sample

    with patch("src.ui.cards.detail.get_select_authorized_table_names") as mock_get_auth, \
         patch("src.ui.cards.detail.st") as mock_st:
        mock_get_auth.return_value = set()
        mock_st.session_state = {"user_groups": ["group1"]}
        render_data_sample("unauthorized.table")
        mock_st.error.assert_called()


# --- Functional Tests (AppTest) ---

# Get translated strings for exact assertions based on the locale source of truth
with open("locale/en.json", "r") as f:
    en_locale = json.load(f)

# Mocked UI Wrapper for testing dialogs
# Note: AppTest handles st.dialog natively, so we DON'T mock it here.
def table_editor_app(table_name, current_desc, current_steward):
    from src.ui.cards.detail import render_table_metadata_editor
    render_table_metadata_editor(table_name, current_desc, current_steward)

def data_sample_app(table_name):
    from src.ui.cards.detail import render_data_sample
    render_data_sample(table_name)

def table_business_name_editor_app(table_full_name, current_name_en, current_name_fr, current_def_en, current_def_fr):
    from src.ui.cards.detail import render_table_business_name_editor
    render_table_business_name_editor(table_full_name, current_name_en, current_name_fr, current_def_en, current_def_fr)

class TestRenderTableBusinessNameEditor:
    @patch("src.ui.cards.detail.save_table_business_name")
    @patch("src.ui.cards.detail.st.rerun")
    def test_render_table_business_name_editor_save(self, mock_rerun, mock_save):
        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "old en", "old fr", "old def en", "old def fr")).run()
        at.text_input[0].set_value("new en")
        at.text_input[1].set_value("new fr")
        at.text_area[0].set_value("new def en")
        at.text_area[1].set_value("new def fr")
        at.button[0].click().run()

        mock_save.assert_called_once_with("cat.sch.tbl", "new en", "new fr", "new def en", "new def fr")
        mock_rerun.assert_called_once()
        assert not at.exception
        assert not at.error

    @patch("src.ui.cards.detail.save_table_business_name")
    @patch("src.ui.cards.detail.st.rerun")
    def test_render_table_business_name_editor_exception(self, mock_rerun, mock_save):
        mock_save.side_effect = Exception("DB Error")

        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "old en", "old fr", "old def en", "old def fr")).run()
        at.text_input[0].set_value("new en")
        at.button[0].click().run()

        mock_save.assert_called_once()
        mock_rerun.assert_not_called()
        assert len(at.error) > 0
        assert at.error[0].value == en_locale["common"]["error"]

    @patch("src.ui.cards.detail.save_table_business_name")
    @patch("src.ui.cards.detail.st.rerun")
    def test_render_table_business_name_editor_permission_error(self, mock_rerun, mock_save):
        mock_save.side_effect = PermissionError("Not allowed")

        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "old en", "old fr", "old def en", "old def fr")).run()
        at.text_input[0].set_value("new en")
        at.button[0].click().run()

        mock_save.assert_called_once()
        mock_rerun.assert_not_called()
        assert len(at.error) > 0
        assert at.error[0].value == en_locale["detail"]["unauthorized"]

    @patch("src.ui.cards.detail.save_table_business_name")
    @patch("src.ui.cards.detail.st.rerun")
    def test_render_table_business_name_editor_value_error(self, mock_rerun, mock_save):
        mock_save.side_effect = ValueError("Invalid input")

        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "old en", "old fr", "old def en", "old def fr")).run()
        at.text_input[0].set_value("new en")
        at.button[0].click().run()

        mock_save.assert_called_once()
        mock_rerun.assert_not_called()
        assert len(at.error) > 0
        assert at.error[0].value == "Invalid input"

    @patch("src.ui.cards.detail.get_table_business_name_override")
    def test_render_table_business_name_editor_fetch_defaults(self, mock_storage):
        mock_storage.return_value = {
            "business_name_en": "fetched_en",
            "business_name_fr": "fetched_fr",
            "business_definition_en": "fetched_def_en",
            "business_definition_fr": "fetched_def_fr"
        }

        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "", "", "", "")).run()

        mock_storage.assert_called_once_with("cat.sch.tbl")
        assert at.text_input[0].value == "fetched_en"
        assert at.text_input[1].value == "fetched_fr"
        assert at.text_area[0].value == "fetched_def_en"
        assert at.text_area[1].value == "fetched_def_fr"

    @patch("src.ui.cards.detail.get_table_business_name_override")
    def test_render_table_business_name_editor_fetch_defaults_exception(self, mock_storage):
        mock_storage.side_effect = Exception("Storage error")

        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "", "", "", "")).run()

        mock_storage.assert_called_once_with("cat.sch.tbl")
        # Should catch the error and log it, then render with empty fields
        assert at.text_input[0].value == ""
        assert at.text_input[1].value == ""

    @patch("src.ui.cards.detail.save_table_business_name")
    @patch("src.ui.cards.detail.st.rerun")
    def test_render_table_business_name_editor_cancel(self, mock_rerun, mock_save):
        at = AppTest.from_function(table_business_name_editor_app, args=("cat.sch.tbl", "old en", "old fr", "old def en", "old def fr")).run()
        at.button[1].click().run()

        mock_save.assert_not_called()
        mock_rerun.assert_called_once()


class TestRenderTableMetadataEditor:
    @patch("src.ui.cards.detail.save_table_metadata")
    def test_render_table_metadata_editor_save(self, mock_save):
        at = AppTest.from_function(table_editor_app, args=("cat.sch.tbl", "old desc", "old@steward.com")).run()

        # The editor renders a markdown title, a text area, a text input, and two buttons
        at.text_area[0].set_value("new desc")
        at.text_input[0].set_value("new@steward.com")
        at.button[0].click().run()

        mock_save.assert_called_once_with("cat.sch.tbl", description="new desc", steward_email="new@steward.com")
        assert not at.exception
        assert not at.error

    @patch("src.ui.cards.detail.save_table_metadata")
    def test_render_table_metadata_editor_invalid_email(self, mock_save):
        at = AppTest.from_function(table_editor_app, args=("cat.sch.tbl", "old desc", "old@steward.com")).run()

        at.text_input[0].set_value("invalidemail")
        at.button[0].click().run()

        mock_save.assert_not_called()
        assert at.error[0].value == en_locale["detail"]["invalid_email"]

    @patch("src.ui.cards.detail.save_table_metadata")
    def test_render_table_metadata_editor_exception(self, mock_save):
        mock_save.side_effect = Exception("DB Error")
        at = AppTest.from_function(table_editor_app, args=("cat.sch.tbl", "old desc", "old@steward.com")).run()

        at.button[0].click().run()

        mock_save.assert_called_once()
        expected_error = en_locale["common"]["error"]
        assert at.error[0].value == expected_error

    @patch("src.ui.cards.detail.save_table_metadata")
    def test_render_table_metadata_editor_cancel(self, mock_save):
        at = AppTest.from_function(table_editor_app, args=("cat.sch.tbl", "old desc", "old@steward.com")).run()

        at.button[1].click().run()

        mock_save.assert_not_called()
        assert not at.exception
        assert not at.error


class TestRenderDataSample:
    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    def test_render_data_sample_unauthorized(self, mock_auth):
        mock_auth.return_value = {"other.table"}
        at = AppTest.from_function(data_sample_app, args=("cat.sch.tbl",)).run()

        assert at.error[0].value == en_locale["detail"]["unauthorized"]

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    @patch("src.ui.cards.detail.requests.post")
    def test_render_data_sample_invalid_table_name_in_prod(self, mock_post, mock_demo, mock_auth, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
        monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")
        mock_auth.return_value = {"invalid-name"}
        mock_demo.return_value = False

        def app_with_token():
            import streamlit as st
            st.session_state["auth_token"] = {"access_token": "tok-123"}
            from src.ui.cards.detail import render_data_sample
            render_data_sample("invalid-name")

        at = AppTest.from_function(app_with_token).run()
        mock_post.assert_not_called()
        assert at.error[0].value == en_locale["detail"]["preview_error"]

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    def test_render_data_sample_demo_mode(self, mock_demo, mock_auth):
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = True

        at = AppTest.from_function(data_sample_app, args=("cat.sch.tbl",)).run()

        assert len(at.dataframe) == 1
        df = at.dataframe[0].value
        assert "status" in df.columns
        assert list(df["status"]) == ["NEW", "SHIPPED", "CLOSED"]

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    def test_render_data_sample_bounded_height(self, mock_demo, mock_auth):
        import streamlit as st
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = True

        with patch.object(st, "dataframe", wraps=st.dataframe) as mock_df:
            at = AppTest.from_function(data_sample_app, args=("cat.sch.tbl",)).run()

        assert not at.exception
        mock_df.assert_called_once()
        height = mock_df.call_args.kwargs.get("height")
        assert height is not None and 160 <= height <= 600

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    def test_render_data_sample_gated_when_live_preview_disabled(self, mock_demo, mock_auth, monkeypatch):
        monkeypatch.delenv("ENABLE_LIVE_DATA_PREVIEW", raising=False)
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = False

        at = AppTest.from_function(data_sample_app, args=("cat.sch.tbl",)).run()

        assert len(at.dataframe) == 0
        assert len(at.info) == 1
        assert at.info[0].value == en_locale["detail"]["preview_disabled"]

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    def test_render_data_sample_requires_delegated_token(self, mock_demo, mock_auth, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
        monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = False

        at = AppTest.from_function(data_sample_app, args=("cat.sch.tbl",)).run()

        assert len(at.dataframe) == 0
        assert len(at.warning) == 1
        assert at.warning[0].value == en_locale["detail"]["preview_token_required"]

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    @patch("src.ui.cards.detail.requests.post")
    def test_render_data_sample_prod_query(self, mock_post, mock_demo, mock_auth, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
        monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = False
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"rows": [{"col": 1}, {"col": 2}]}

        def app_with_token():
            import streamlit as st
            st.session_state["auth_token"] = {"access_token": "delegated-tok"}
            from src.ui.cards.detail import render_data_sample
            render_data_sample("cat.sch.tbl")

        at = AppTest.from_function(app_with_token).run()

        mock_post.assert_called_once()
        assert mock_post.call_args[0][0] == "https://table-data.internal/api/v1/tables/cat/sch/tbl/query"
        assert mock_post.call_args[1]["headers"]["Authorization"] == "Bearer delegated-tok"
        assert len(at.dataframe) == 1

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    @patch("src.ui.cards.detail.requests.post")
    def test_render_data_sample_prod_query_no_data(self, mock_post, mock_demo, mock_auth, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
        monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = False
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"rows": []}

        def app_with_token():
            import streamlit as st
            st.session_state["auth_token"] = {"access_token": "delegated-tok"}
            from src.ui.cards.detail import render_data_sample
            render_data_sample("cat.sch.tbl")

        at = AppTest.from_function(app_with_token).run()

        assert len(at.dataframe) == 0
        assert len(at.markdown) > 0
        assert en_locale["detail"]["preview_needs_data"] in at.markdown[-1].value

    @patch("src.ui.cards.detail.get_select_authorized_table_names")
    @patch("src.ui.cards.detail.is_demo_mode")
    @patch("src.ui.cards.detail.requests.post")
    def test_render_data_sample_exception(self, mock_post, mock_demo, mock_auth, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
        monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")
        mock_auth.return_value = {"cat.sch.tbl"}
        mock_demo.return_value = False
        mock_post.side_effect = Exception("Fetch Error")

        def app_with_token():
            import streamlit as st
            st.session_state["auth_token"] = {"access_token": "delegated-tok"}
            from src.ui.cards.detail import render_data_sample
            render_data_sample("cat.sch.tbl")

        at = AppTest.from_function(app_with_token).run()

        assert len(at.error) > 0
        assert at.error[0].value == en_locale["detail"]["preview_error"]

def test_save_table_metadata_exception():
    from streamlit.testing.v1 import AppTest
    from unittest.mock import patch

    def render_editor():
        import streamlit as st
        from src.ui.cards.detail import render_table_metadata_editor

        st.session_state["user_email"] = "test@example.com"
        render_table_metadata_editor("main.sales.orders", "Current description", "steward@example.com")

    at = AppTest.from_function(render_editor)

    with patch("src.ui.cards.detail.save_table_metadata", side_effect=Exception("Save Exception")), \
         patch("src.ui.cards.detail.t", side_effect=lambda k, **kw: k), \
         patch("src.auth.is_admin", return_value=True):

        at.run()

        save_button = next(b for b in at.button if b.label == "common.save")
        save_button.click().run()

        assert not at.exception
        assert len(at.error) > 0
        assert at.error[0].value == "common.error"

def test_save_table_business_name_exception():
    from streamlit.testing.v1 import AppTest
    from unittest.mock import patch

    def render_editor():
        import streamlit as st
        from src.ui.cards.detail import render_table_business_name_editor

        st.session_state["user_email"] = "test@example.com"
        render_table_business_name_editor("main.sales.orders", "En Name", "Fr Name", "En Def", "Fr Def")

    at = AppTest.from_function(render_editor)

    with patch("src.ui.cards.detail.save_table_business_name", side_effect=Exception("Save Exception")), \
         patch("src.ui.cards.detail.t", side_effect=lambda k, **kw: k), \
         patch("src.auth.is_admin", return_value=True):

        at.run()

        save_button = next(b for b in at.button if b.label == "common.save")
        save_button.click().run()

        assert not at.exception
        assert len(at.error) > 0
        assert at.error[0].value == "common.error"
