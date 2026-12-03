from unittest.mock import patch
from streamlit.testing.v1 import AppTest
import pandas as pd

@patch("src.pages.glossary.get_authorized_table_names", return_value={"catalog.schema.visible"})
def test_glossary_unauthorized_table(mock_auth):
    mock_glossary = pd.DataFrame([
        {
            "term": "Test Term",
            "definition": "Definition",
            "domain": "Finance",
            "steward": "steward",
            "related_tables": ["catalog.schema.visible", "catalog.schema.hidden"],
            "calculation": "calc"
        }
    ])
    with patch("src.pages.glossary.get_glossary_terms", return_value=mock_glossary):
        def app():
            from src.pages import glossary
            glossary.render_glossary(["group1"])

        at = AppTest.from_function(app).run()
        at.selectbox(key="glossary_search").set_value("Test Term").run()

        # "catalog.schema.visible" should be rendered
        buttons = [b for b in at.button if b.label == "Explore visible →"]
        assert len(buttons) == 1

        # "catalog.schema.hidden" should NOT be rendered
        hidden_buttons = [b for b in at.button if b.label == "Explore hidden →"]
        assert len(hidden_buttons) == 0

@patch("src.pages.glossary.get_authorized_table_names", return_value={"catalog.schema.visible"})
@patch("src.pages.glossary._pref_upsert")
@patch("src.pages.glossary._pref_delete")
def test_glossary_bookmarks(mock_del, mock_upsert, mock_auth):
    mock_glossary = pd.DataFrame([
        {
            "term": "Test Term",
            "definition": "Definition",
            "domain": "Finance",
            "steward": "steward",
            "related_tables": ["catalog.schema.visible"],
            "calculation": "calc"
        }
    ])
    with patch("src.pages.glossary.get_glossary_terms", return_value=mock_glossary):
        def app():
            import streamlit as st
            if "bookmarks" not in st.session_state:
                st.session_state.bookmarks = set()
            from src.pages import glossary
            glossary.render_glossary(["group1"])

        at = AppTest.from_function(app).run()
        at.selectbox(key="glossary_search").set_value("Test Term").run()

        # Click to add bookmark (label "☆")
        star_btns = [b for b in at.button if b.label == "☆"]
        assert len(star_btns) == 1
        star_btns[0].click().run()

        mock_upsert.assert_called_once_with("catalog.schema.visible", "bookmark")

        # Click to remove bookmark (label "★")
        star_btns = [b for b in at.button if b.label == "★"]
        assert len(star_btns) == 1
        star_btns[0].click().run()

        mock_del.assert_called_once_with("catalog.schema.visible", "bookmark")


def test_glossary_concept_map_excludes_unauthorized_tables():
    from src.pages import glossary

    term_row = {
        "term": "Revenue",
        "related_tables": ["catalog.schema.visible", "catalog.schema.hidden"],
    }
    with patch("src.pages.glossary.components.html") as mock_html:
        glossary._render_concept_map(
            "Revenue",
            term_row,
            authorized_fns={"catalog.schema.visible"},
        )

    assert mock_html.call_count == 1
    rendered_html = mock_html.call_args[0][0]
    assert "catalog.schema.visible" in rendered_html
    assert "catalog.schema.hidden" not in rendered_html
