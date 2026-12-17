import json
import pandas as pd
from unittest.mock import patch
from pathlib import Path

from streamlit.testing.v1 import AppTest
with open('locale/en.json') as f:
    en_locale = json.load(f)


def render_discovery_page_app():
    from unittest.mock import patch
    import pandas as pd
    from src.ui.cards.discovery import render_discovery

    def mock_get_auth_tables(groups):
        return pd.DataFrame({'full_name': ['main.sales.orders',
            'main.finance.ledger', 'main.marketing.leads'], 'table_name': [
            'orders', 'ledger', 'leads'], 'catalog_name': ['main', 'main',
            'main'], 'schema_name': ['sales', 'finance', 'marketing'],
            'table_description': ['Sales orders', 'Finance ledger',
            'Marketing leads'], 'updated_at': [pd.Timestamp('2023-01-01'),
            pd.Timestamp('2023-01-02'), pd.Timestamp('2023-01-03')],
            'dq_grade': ['A', 'B', 'C'], 'dq_score': [1.0, 0.8, 0.5],
            'dq_status': ['pass', 'pass', 'fail']})
    with patch('src.ui.cards.discovery.get_authorized_tables', side_effect=
        mock_get_auth_tables), patch(
        'src.ui.cards.discovery.get_authorized_table_names', return_value={
        'main.sales.orders', 'main.finance.ledger', 'main.marketing.leads'}):
        render_discovery(['finance', 'sales'])


def render_discovery_page_app_empty():
    from unittest.mock import patch
    import pandas as pd
    from src.ui.cards.discovery import render_discovery

    def mock_get_auth_tables(groups):
        return pd.DataFrame()
    with patch('src.ui.cards.discovery.get_authorized_tables', side_effect=
        mock_get_auth_tables), patch(
        'src.ui.cards.discovery.get_authorized_table_names', return_value=set()
        ):
        render_discovery(['finance', 'sales'])


class TestDiscoveryTabs:

    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_tabs_render_notable(self, mock_get_posts):
        mock_get_posts.return_value = []
        at = AppTest.from_function(render_discovery_page_app).run()
        html = [m.value for m in at.markdown]
        assert any(en_locale['personalization']['tab_notable'] in val for
            val in html)
        assert any("Sales orders" in card.proto.body for card in at.get("html"))

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_tabs_render_bookmarks(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'bookmarks'
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['bookmarks'] = {'main.sales.orders'}
        at.run()
        html = [m.value for m in at.markdown]
        assert any('My Bookmarks' in val for val in html)
        assert any("Sales orders" in card.proto.body for card in at.get("html"))

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_tabs_render_recent(self, mock_get_posts, mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'recent'
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['recent_views'] = ['main.finance.ledger']
        at.run()
        html = [m.value for m in at.markdown]
        assert any(en_locale['personalization']['tab_recent'] in val for
            val in html)
        assert any("Finance ledger" in card.proto.body for card in at.get("html"))

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_recommended_tab(self, mock_get_posts, mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'recommended'
        at = AppTest.from_function(render_discovery_page_app).run()
        with patch('src.ui.cards.discovery._get_recommended_tables',
            return_value=['main.sales.orders']):
            at.run()
            html = [m.value for m in at.markdown]
            assert any(en_locale['personalization']['recommended_title'] in
                val for val in html)
            assert any("Sales orders" in card.proto.body for card in at.get("html"))

    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_table_click(self, mock_get_posts):
        mock_get_posts.return_value = []
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['group_filter'] = 'finance'
        at.run()
        btn = None
        for b in at.button:
            if b.key and b.key.startswith('notable_open_main.sales.orders'):
                btn = b
                break
        if btn:
            btn.click().run()
            assert at.query_params['tab'] == 'search' or at.query_params['tab'
                ] == ['search']

    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_toggle_bookmark(self, mock_get_posts):
        mock_get_posts.return_value = []
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['group_filter'] = 'finance'
        at.session_state['bookmarks'] = set()
        at.run()
        btn = None
        for b in at.button:
            if b.key and b.key.startswith('notable_bk_main.sales.orders'):
                btn = b
                break
        if btn:
            btn.click().run()
            assert 'main.sales.orders' in at.session_state['bookmarks']
        btn = None
        for b in at.button:
            if b.key and b.key.startswith('notable_bk_main.sales.orders'):
                btn = b
                break
        if btn:
            btn.click().run()
            assert 'main.sales.orders' not in at.session_state['bookmarks']

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_tabs_render_col_bookmarks(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'bookmarks'
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['bookmarks'] = set()
        at.session_state['col_bookmarks'] = {'main.sales.orders::amount'}
        at.run()
        html = [m.value for m in at.markdown]
        assert any('amount' in val for val in html)
        assert any('main · sales · orders' in val for val in html)

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_col_bookmark_click(self, mock_get_posts, mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'bookmarks'
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['bookmarks'] = set()
        at.session_state['col_bookmarks'] = {'main.sales.orders::amount'}
        at.run()
        btn = None
        for b in at.button:
            if b.key == 'colbk_open_main.sales.orders::amount':
                btn = b
                break
        if btn:
            btn.click().run()
            assert at.query_params['tab'] == 'search' or at.query_params['tab'
                ] == ['search']

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_col_bookmark_remove(self, mock_get_posts, mock_seg_ctrl
        ):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'bookmarks'
        at = AppTest.from_function(render_discovery_page_app).run()
        at.session_state['bookmarks'] = set()
        at.session_state['col_bookmarks'] = {'main.sales.orders::amount'}
        at.run()
        btn = None
        for b in at.button:
            if b.key == 'colbk_rm_main.sales.orders::amount':
                btn = b
                break
        if btn:
            btn.click().run()
            assert 'main.sales.orders::amount' not in at.session_state[
                'col_bookmarks']

    @patch('src.ui.cards.discovery.get_active_posts')
    @patch('src.ui.cards.discovery.is_admin', return_value=True)
    @patch('src.ui.cards.discovery._show_delete_cms_dialog')
    def test_discovery_render_cms_banner(self, mock_delete, mock_is_admin,
        mock_get_posts):
        mock_get_posts.return_value = [{'post_id': '1', 'post_type':
            'announcement', 'title': 'Welcome', 'body': 'Hello world',
            'author_email': 'admin@example.com', 'created_at': pd.Timestamp
            ('2023-01-01')}, {'post_id': '2', 'post_type': 'featured_table',
            'title': 'Important Data', 'body': 'Check this', 'author_email':
            'admin@example.com', 'created_at': pd.Timestamp('2023-01-01'),
            'table_ref': 'main.sales.orders'}]
        at = AppTest.from_function(render_discovery_page_app).run()
        html = [m.value for m in at.markdown]
        assert any('Welcome' in val for val in html)
        assert any('Hello world' in val for val in html)
        assert any('Important Data' in val for val in html)
        btn = None
        for b in at.button:
            if b.key == 'cms_nav_2':
                btn = b
                break
        if btn:
            btn.click().run()
            assert at.query_params['tab'] == 'search' or at.query_params['tab'
                ] == ['search']
        at = AppTest.from_function(render_discovery_page_app).run()
        btn = None
        for b in at.button:
            if b.key == 'cms_del_1':
                btn = b
                break
        if btn:
            btn.click().run()
            mock_delete.assert_called_once_with('1')

    @patch('src.ui.cards.discovery._duckdb_available', return_value=True)
    @patch('src.ui.cards.discovery.is_demo_mode', return_value=False)
    @patch('src.ui.cards.discovery.run_query')
    def test_get_recommended_tables(self, mock_query, mock_demo, mock_duckdb):
        from src.ui.cards.discovery import _get_recommended_tables
        mock_query.return_value = pd.DataFrame()
        assert _get_recommended_tables({'main.sales.orders'}) == []
        mock_query.return_value = pd.DataFrame({'object_name': [
            'main.sales.orders', 'main.finance.ledger',
            'main.marketing.leads'], 'views': [10, 5, 2]})
        auth_tables = {'main.sales.orders', 'main.finance.ledger'}
        with patch('streamlit.session_state', {'recent_views': [
            'main.finance.ledger']}):
            res = _get_recommended_tables(auth_tables)
            assert res == ['main.sales.orders']
        mock_query.side_effect = Exception('DB error')
        assert _get_recommended_tables(auth_tables) == []

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_recommended_tab_empty(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'recommended'
        at = AppTest.from_function(render_discovery_page_app).run()
        with patch('src.ui.cards.discovery._get_recommended_tables',
            return_value=[]):
            at.run()
            html = [m.value for m in at.markdown]
            assert any(en_locale['personalization']['recommended_title'] in
                val for val in html)
            assert any(en_locale['personalization']['recommended_empty'] in
                m.value for m in at.markdown)

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_recommended_tab_all_empty(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'recommended'
        at = AppTest.from_function(render_discovery_page_app_empty).run()
        at.run()
        assert any(en_locale['personalization']['recommended_empty'] in m.
            value for m in at.markdown)

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_recent_tab_empty_auth(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'recent'
        at = AppTest.from_function(render_discovery_page_app_empty).run()
        at.session_state['recent_views'] = ['main.finance.ledger']
        at.run()
        assert any(en_locale['personalization']['no_recent'] in m.value for
            m in at.markdown)

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_bookmarks_tab_empty_auth(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'bookmarks'
        at = AppTest.from_function(render_discovery_page_app_empty).run()
        at.session_state['bookmarks'] = {'main.finance.ledger'}
        at.run()
        assert any(en_locale['personalization']['no_bookmarks'] in m.value for
            m in at.markdown)

    @patch('src.ui.cards.discovery.st.segmented_control')
    @patch('src.ui.cards.discovery.get_active_posts')
    def test_discovery_notable_tab_empty_auth(self, mock_get_posts,
        mock_seg_ctrl):
        mock_get_posts.return_value = []
        mock_seg_ctrl.return_value = 'notable'
        at = AppTest.from_function(render_discovery_page_app_empty).run()
        at.session_state['group_filter'] = 'finance'
        at.run()
        assert any(en_locale['discovery']['no_updates'] in m.value for m in
            at.markdown)


@patch('src.ui.cards.discovery.get_unread_notifications')
@patch('src.ui.cards.discovery.mark_read')
@patch('src.ui.cards.discovery.mark_all_read')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notifications_strip(mock_get_posts, mock_mark_all,
    mock_mark_read, mock_get_unread):
    mock_get_posts.return_value = []
    mock_get_unread.return_value = [{'notification_id': 'n1',
        'table_full_name': 'main.sales.orders', 'summary': 'Schema changed',
        'changed_by': 'admin'}]
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['user_oid'] = 'test_user'
    at.run()
    html = [m.value for m in at.markdown]
    assert any('main.sales.orders' in val for val in html)
    assert any('Schema changed' in val for val in html)
    btn = None
    for b in at.button:
        if b.key == 'notif_dismiss_n1':
            btn = b
            break
    if btn:
        btn.click().run()
        mock_mark_read.assert_called_once_with('n1')
    mock_get_unread.return_value = [{'notification_id': 'n1',
        'table_full_name': 'main.sales.orders', 'summary': 'Schema changed',
        'changed_by': 'admin'}, {'notification_id': 'n2', 'table_full_name':
        'main.sales.customers', 'summary': 'Data updated', 'changed_by': ''}]
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['user_oid'] = 'test_user'
    at.run()
    btn = None
    for b in at.button:
        if b.key == 'notif_mark_all':
            btn = b
            break
    if btn:
        btn.click().run()
        mock_mark_all.assert_called_once_with('test_user')


@patch('src.ui.cards.discovery.get_unread_notifications')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notifications_empty(mock_get_posts, mock_get_unread):
    mock_get_posts.return_value = []
    mock_get_unread.return_value = []
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['user_oid'] = 'test_user'
    at.run()
    has_mark_all = any(b.key == 'notif_mark_all' for b in at.button if b.key)
    assert not has_mark_all


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_recent_exception_fallback(m1, m2):
    m1.return_value = []
    m2.return_value = 'recent'

    def app_wrapper():

        def fail_auth_tables(*args, **kwargs):
            raise Exception('DB ERROR')
        from unittest.mock import patch
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_table_names',
            side_effect=fail_auth_tables):
            render_discovery(['finance', 'sales'])
    at = AppTest.from_function(app_wrapper).run()
    at.session_state['recent_views'] = ['test']
    at.run()
    assert not at.exception
    assert len(at.error) > 0 or len(at.info) > 0 or len(at.warning) > 0


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_bookmarks_exception_fallback(m1, m2):
    m1.return_value = []
    m2.return_value = 'bookmarks'

    def app_wrapper():

        def fail_auth_tables(*args, **kwargs):
            raise Exception('DB ERROR')
        from unittest.mock import patch
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_table_names',
            side_effect=fail_auth_tables):
            render_discovery(['finance', 'sales'])
    at = AppTest.from_function(app_wrapper).run()
    at.session_state['bookmarks'] = {'test'}
    at.run()
    assert not at.exception
    assert len(at.error) > 0 or len(at.info) > 0 or len(at.warning) > 0


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notable_exception_fallback(m1, m2):
    m1.return_value = []
    m2.return_value = 'notable'

    def app_wrapper():

        def fail_auth_tables(*args, **kwargs):
            raise Exception('DB ERROR')
        from unittest.mock import patch
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_tables',
            side_effect=fail_auth_tables):
            render_discovery(['finance', 'sales'])
    at = AppTest.from_function(app_wrapper).run()
    assert not at.exception
    assert len(at.error) > 0


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_recommended_exception_fallback(m1, m2):
    m1.return_value = []
    m2.return_value = 'recommended'

    def app_wrapper():

        def fail_auth_tables(*args, **kwargs):
            raise Exception('DB ERROR')
        from unittest.mock import patch
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery._get_recommended_tables',
            side_effect=fail_auth_tables):
            render_discovery(['finance', 'sales'])
    at = AppTest.from_function(app_wrapper).run()
    at.session_state['group_filter'] = 'finance'
    at.run()
    assert not at.exception
    assert len(at.error) > 0 or len(at.info) > 0 or len(at.warning) > 0


@patch('src.ui.cards.discovery.is_admin', return_value=False)
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_render_cms_banner_not_admin(mock_get_posts, mock_is_admin):
    mock_get_posts.return_value = [{'post_id': '1', 'post_type':
        'announcement', 'title': 'Welcome', 'body': 'Hello world',
        'author_email': 'admin@example.com', 'created_at': pd.Timestamp(
        '2023-01-01')}, {'post_id': '2', 'post_type': 'featured_table',
        'title': 'Important Data', 'body': 'Check this', 'author_email':
        'admin@example.com', 'created_at': pd.Timestamp('2023-01-01'),
        'table_ref': 'main.sales.orders'}]

    def dummy_render_cms_banner():
        from src.ui.cards.discovery import render_cms_banner
        import streamlit as st
        st.session_state['bookmarks'] = set()
        render_cms_banner()
    at = AppTest.from_function(dummy_render_cms_banner).run()
    html = [m.value for m in at.markdown]
    assert any('Welcome' in val for val in html)
    assert any('Important Data' in val for val in html)
    btn = None
    for b in at.button:
        if b.key == 'cms_nav_2':
            btn = b
            break
    assert btn is not None
    btn.click().run()
    assert 'search' in at.query_params['tab']
    assert at.session_state['dd_search_override'] == 'orders'


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_tabs_none_selected(mock_get_posts, mock_seg_ctrl):
    mock_get_posts.return_value = []
    mock_seg_ctrl.return_value = None
    at = AppTest.from_function(render_discovery_page_app).run()
    html = [m.value for m in at.markdown]
    assert any(en_locale['personalization']['tab_notable'] in val for val in
        html)


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_no_groups(mock_get_posts, mock_seg_ctrl):
    mock_get_posts.return_value = []
    mock_seg_ctrl.return_value = 'notable'

    def dummy_app():
        from src.ui.cards.discovery import render_discovery
        render_discovery([])
    at = AppTest.from_function(dummy_app).run()
    assert any(en_locale['discovery']['no_groups'] in m.value for m in at.
        markdown)

    def dummy_app_none():
        from src.ui.cards.discovery import render_discovery
        render_discovery(['none'])
    at2 = AppTest.from_function(dummy_app_none).run()
    assert any(en_locale['discovery']['no_groups'] in m.value for m in at2.
        markdown)


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_bookmarks_tab_empty(mock_get_posts, mock_seg_ctrl):
    mock_get_posts.return_value = []
    mock_seg_ctrl.return_value = 'bookmarks'
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['bookmarks'] = {'main.nonexistent.table'}
    at.run()
    assert any(en_locale['personalization']['no_bookmarks'] in m.value for
        m in at.markdown)


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_recent_tab_empty_views(mock_get_posts, mock_seg_ctrl):
    mock_get_posts.return_value = []
    mock_seg_ctrl.return_value = 'recent'
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['recent_views'] = ['main.nonexistent.table']
    at.run()
    assert any(en_locale['personalization']['no_recent'] in m.value for m in
        at.markdown)


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_col_bookmark_invalid_and_unauthorized(mock_get_posts,
    mock_seg_ctrl):
    mock_get_posts.return_value = []
    mock_seg_ctrl.return_value = 'bookmarks'
    at = AppTest.from_function(render_discovery_page_app).run()
    at.session_state['col_bookmarks'] = {'invalid_bookmark_format',
        'main.unauthorized.table::amount'}
    at.run()
    html = [m.value for m in at.markdown]
    assert not any('invalid_bookmark_format' in val for val in html)
    assert not any('unauthorized' in val for val in html)


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_bookmarks_tab_df_empty(m1, m2):
    m1.return_value = []
    m2.return_value = 'bookmarks'

    def app_wrapper():
        from unittest.mock import patch
        import pandas as pd
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_table_names',
            return_value=['test_table']), patch(
            'src.ui.cards.discovery.get_authorized_tables', return_value=pd
            .DataFrame(columns=['full_name'])):
            render_discovery(['finance'])
    at = AppTest.from_function(app_wrapper).run()
    at.session_state['bookmarks'] = {'test_table'}
    at.run()
    assert not at.exception


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_recent_tab_df_empty(m1, m2):
    m1.return_value = []
    m2.return_value = 'recent'

    def app_wrapper():
        from unittest.mock import patch
        import pandas as pd
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_table_names',
            return_value=['test_table']), patch(
            'src.ui.cards.discovery.get_authorized_tables', return_value=pd
            .DataFrame(columns=['full_name'])):
            render_discovery(['finance'])
    at = AppTest.from_function(app_wrapper).run()
    at.session_state['recent_views'] = ['test_table']
    at.run()
    assert not at.exception


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notable_no_group(m1, m2):
    m1.return_value = []
    m2.return_value = 'notable'

    def app_wrapper():
        from src.ui.cards.discovery import render_discovery
        render_discovery([''])
    at = AppTest.from_function(app_wrapper).run()
    assert not at.exception


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notable_dq_score_none(m1, m2):
    m1.return_value = []
    m2.return_value = 'notable'

    def app_wrapper():
        from src.ui.cards.discovery import _render_dq_badge
        assert _render_dq_badge(None, 'Pass') == ''
    at = AppTest.from_function(app_wrapper).run()
    assert not at.exception


@patch('src.ui.cards.discovery.st.segmented_control')
@patch('src.ui.cards.discovery.get_active_posts')
def test_discovery_notable_exception_fallback_get_authorized_tables(m1, m2):
    m1.return_value = []
    m2.return_value = 'notable'

    def app_wrapper():

        def fail_auth_tables(*args, **kwargs):
            raise Exception('DB ERROR')
        from unittest.mock import patch
        from src.ui.cards.discovery import render_discovery
        with patch('src.ui.cards.discovery.get_authorized_tables',
            side_effect=fail_auth_tables):
            render_discovery(['finance', 'sales'])
    at = AppTest.from_function(app_wrapper).run()
    assert not at.exception
    assert len(at.error) > 0

@patch("src.ui.cards.discovery.st.segmented_control")
@patch("src.ui.cards.discovery.get_active_posts")
def test_discovery_recommended_tab_df_empty(m1, m2):
    m1.return_value = []
    m2.return_value = "recommended"

    def app_wrapper():
        from unittest.mock import patch
        import pandas as pd
        from src.ui.cards.discovery import render_discovery
        with patch("src.ui.cards.discovery.get_authorized_table_names", return_value=["test_table"]), \
             patch("src.ui.cards.discovery._get_recommended_tables", return_value=["test_table"]), \
             patch("src.ui.cards.discovery.get_authorized_tables", return_value=pd.DataFrame(columns=["full_name"])):
            render_discovery(["finance"])

    at = AppTest.from_function(app_wrapper).run()
    assert not at.exception


def test_discovery_notable_shows_single_user_group_and_multi_group_all():
    def _single_group_app():
        from unittest.mock import patch
        import pandas as pd
        from src.ui.cards.discovery import render_discovery

        with patch("src.ui.cards.discovery.get_active_posts", return_value=[]), \
             patch("src.ui.cards.discovery.get_authorized_tables", return_value=pd.DataFrame()) as mock_tables:
            render_discovery(("hr_group", "all_employees", "SELECT_ALL_USERS"))
            mock_tables.assert_called_once_with(("hr_group", "all_employees", "SELECT_ALL_USERS"))

    at_hr = AppTest.from_function(_single_group_app).run()
    assert not at_hr.exception
    assert any("hr_group" in i.value for i in at_hr.info)

    def _multi_group_app():
        from unittest.mock import patch
        import pandas as pd
        from src.ui.cards.discovery import render_discovery

        groups = ("finance_group", "research_group", "hr_group", "it_group", "SELECT_ALL_USERS")
        with patch("src.ui.cards.discovery.get_active_posts", return_value=[]), \
             patch("src.ui.cards.discovery.get_authorized_tables", return_value=pd.DataFrame()) as mock_tables:
            render_discovery(groups)
            mock_tables.assert_called_once_with(groups)

    at_admin = AppTest.from_function(_multi_group_app).run()
    assert not at_admin.exception
    assert any("research_group" in i.value and "hr_group" in i.value for i in at_admin.info)


def test_search_detail_grants_uses_session_groups_and_demo_mode_reflects_caller_group(monkeypatch):
    from src.db.queries import run_query

    monkeypatch.setenv("DEMO_DATA", "true")
    df_grants = run_query(
        "SELECT DISTINCT principal, privilege FROM dictionary_cache.permissions_cache WHERE table_full_name = %(table_full_name)s",
        {
            "table_full_name": "main.analytics.transactions",
            "grant_group_0": "hr_group",
            "grant_group_1": "all_employees",
            "grant_group_2": "SELECT_ALL_USERS",
        },
    )
    assert list(df_grants["principal"]) == ["hr_group"]

    def _detail_app():
        import streamlit as st
        import pandas as pd
        from unittest.mock import patch
        from src.pages.search import _render_detail_panel

        st.session_state["user_groups"] = ["hr_group", "all_employees", "SELECT_ALL_USERS"]
        st.session_state["group_filter"] = "SELECT_ALL_USERS"
        row = pd.Series({
            "catalog_name": "main",
            "schema_name": "hr",
            "table_name": "roster",
            "full_name": "main.hr.roster",
            "table_description": "Roster",
            "dq_score": 80,
            "steward_email": "hr@example.com",
        })
        seen_groups = []

        def fake_load(fn, groups):
            seen_groups.append(groups)
            return pd.DataFrame([{"principal": "hr_group", "privilege": "SELECT"}])

        with patch("src.pages.search._load_detail_grants", side_effect=fake_load), \
             patch("src.pages.search.get_table_columns", return_value=pd.DataFrame(columns=["column_name", "data_type", "comment"])), \
             patch("src.pages.search.get_column_overrides", return_value={}), \
             patch("src.pages.search.get_table_steward", return_value="hr@example.com"), \
             patch("src.pages.search.get_table_comments", return_value=[]), \
             patch("src.pages.search.get_multi_hop_lineage", return_value=pd.DataFrame()), \
             patch("src.pages.search.run_query", return_value=pd.DataFrame()):
            _render_detail_panel(row, "main.hr.roster", ("SELECT_ALL_USERS",))
        st.session_state["seen_grant_groups"] = seen_groups

    at = AppTest.from_function(_detail_app).run()
    assert not at.exception
    assert at.session_state["seen_grant_groups"] == [("hr_group", "all_employees", "SELECT_ALL_USERS")]


def test_app_cookie_session_change_overrides_stale_shared_session_and_group_filter(monkeypatch):
    import streamlit as st

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local:8000")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "http://localhost:8000")

    old_session = "demo-session-" + ("a" * 43)
    new_session = "demo-session-" + ("c" * 43)
    at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=15)
    at.session_state["_dd_demo_shared_session"] = old_session
    at.session_state["_dd_demo_session_verified_at"] = 1e12
    at.session_state["authenticated"] = True
    at.session_state["user_groups"] = ["finance_group", "all_employees", "SELECT_ALL_USERS"]
    at.session_state["group_filter"] = "finance_group"
    at.session_state["_prefs_loaded"] = True
    at.query_params["tab"] = "discovery"

    class _CookieView(dict):
        pass

    monkeypatch.setattr(
        type(st.context),
        "cookies",
        property(lambda _self: _CookieView({"dd_portal_session": new_session})),
    )
    with (
        patch("src.demo.handoff.resolve_demo_session", side_effect=lambda s, _u: "hr" if s == new_session else "finance"),
        patch("src.demo.handoff.pop_demo_session_theme", return_value=None),
        patch("src.ui.cards.discovery.get_active_posts", return_value=[]),
        patch("src.ui.cards.discovery.get_authorized_tables", return_value=pd.DataFrame()),
    ):
        at.run()

    assert not at.exception
    assert at.session_state["_dd_demo_shared_session"] == new_session
    assert "hr_group" in at.session_state["user_groups"]
    assert "finance_group" not in at.session_state["user_groups"]
    assert "group_filter" not in at.session_state
