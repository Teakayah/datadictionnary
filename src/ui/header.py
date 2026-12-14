"""UI header and footer components.

Delegates shared brand SVG marks, localized logo rendering, and guarded
header observer JS to ``platform_ui.chrome`` while preserving Dictionary's
navigation tabs, proxy buttons, and public API.

Public API:
    LOGO_MARK_SVG  — inline SVG for the logo mark
    MS_LOGO_SVG    — inline SVG for the Microsoft sign-in button
    render_header() — full navigation header with lang & theme toggles
    render_footer() — standard application footer
"""
from __future__ import annotations

from typing import Optional
import html as _html
import json as _json
import os

import streamlit as st
import streamlit.components.v1 as components

from platform_ui.chrome import (
    LOGO_MARK_SVG as LOGO_MARK_SVG,
    MS_LOGO_SVG as MS_LOGO_SVG,
    build_brand_logo_html,
    build_header_observer_js,
    format_brand_title,
)
from src.config import CATALOG_CACHE, SCHEMA_CACHE
from src.i18n import t, set_locale, get_current_locale
from src.ui.css import (
    VALID_THEME_MODES,
    get_active_brand_profile,
    get_theme_mode,
    set_theme_mode,
)


def _build_brand_logo_html(profile: dict, locale: str) -> str:
    """Render company logo with localized alt text and graceful SVG fallback."""
    return build_brand_logo_html(profile, locale=locale)


def _build_lang_toggle(locale: str) -> str:
    en_active = "dd-lang-active" if locale == "en" else ""
    fr_active = "dd-lang-active" if locale == "fr" else ""

    aria_en = ' aria-current="true"' if locale == "en" else ""
    aria_fr = ' aria-current="true"' if locale == "fr" else ""

    title_en = _html.escape(t("language.switch_to_en"))
    title_fr = _html.escape(t("language.switch_to_fr"))
    aria_lang = _html.escape(t("nav.aria_language_selector"))

    return (
        f'<span class="dd-nav-sep"></span>'
        f'<span class="dd-lang-toggle" aria-label="{aria_lang}">'
        f'<a href="#" data-lang="en" class="dd-lang-opt {en_active}" title="{title_en}"{aria_en}>EN</a>'
        f'<span class="dd-lang-sep">/</span>'
        f'<a href="#" data-lang="fr" class="dd-lang-opt {fr_active}" title="{title_fr}"{aria_fr}>FR</a>'
        f'</span>'
    )


def _build_theme_toggle(theme_mode: str) -> str:
    aria_theme = _html.escape(t("nav.aria_theme_selector"))
    parts = []
    for idx, mode in enumerate(VALID_THEME_MODES):
        active_cls = "dd-lang-active dd-theme-active" if theme_mode == mode else ""
        aria_pressed = "true" if theme_mode == mode else "false"
        label = _html.escape(t(f"theme.{mode}"))
        title = _html.escape(t("theme.switch_to", mode=t(f"theme.{mode}")))
        if idx > 0:
            parts.append('<span class="dd-lang-sep">/</span>')
        parts.append(
            f'<a href="#" data-theme-mode="{mode}" class="dd-theme-opt {active_cls}" '
            f'role="button" aria-pressed="{aria_pressed}" title="{title}">{label}</a>'
        )
    return (
        f'<span class="dd-nav-sep"></span>'
        f'<span class="dd-theme-toggle dd-lang-toggle" role="group" aria-label="{aria_theme}">'
        f'{"".join(parts)}'
        f'</span>'
    )


def _handle_sign_out() -> None:
    # Lazy import breaks the src.auth <-> src.ui.header circular dependency.
    from src.auth import sign_out
    from src.demo.handoff import revoke_demo_session

    session = st.session_state.get("_dd_demo_shared_session")
    if session:
        revoke_demo_session(session, os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip())
        st.session_state["_dd_demo_signed_out"] = session
    for key in ("_dd_portal_theme_synced", "_platform_theme_explicit", "_platform_theme_sync_cookie", "_dd_demo_session_verified_at"):
        st.session_state.pop(key, None)
    sign_out()


def _render_proxy_buttons(tabs: list[str], show_sign_out: bool = False) -> None:
    with st.container():
        st.markdown('<div id="dd-proxy-anchor"></div>', unsafe_allow_html=True)
        for tab_id in tabs:
            if st.button(t(f"nav.{tab_id}"), key=f"nav_{tab_id}"):
                st.query_params["tab"] = tab_id
                if tab_id != "search":
                    st.query_params.pop("table", None)
                st.rerun()
        # on_click fires before rerun so render_header() picks up the new locale/theme.
        st.button("LOCALE_EN", key="lang_btn_en", on_click=set_locale, args=("en",))
        st.button("LOCALE_FR", key="lang_btn_fr", on_click=set_locale, args=("fr",))
        for mode in VALID_THEME_MODES:
            st.button(f"THEME_{mode.upper()}", key=f"theme_btn_{mode}", on_click=set_theme_mode, args=(mode,))
        if show_sign_out:
            st.button("ACTION_SIGNOUT", key="nav_sign_out", on_click=_handle_sign_out)


def _inject_wiring_js(
    tabs: list[str],
    theme_mode: str = "system",
    *,
    locale: str = "en",
    page_title: str | None = None,
    persist_cookie: bool = True,
) -> None:
    tab_map = {tid: t(f"nav.{tid}") for tid in tabs}
    tab_map_js = _json.dumps(tab_map).replace("</", "<\\/")
    nav_labels_js = _json.dumps(list(tab_map.values())).replace("</", "<\\/")
    observer_js = build_header_observer_js(
        theme_mode,
        locale=locale,
        page_title=page_title,
        persist_cookie=persist_cookie,
    )
    st.html(observer_js, unsafe_allow_javascript=True)

    components.html(f"""
    <div style="display:none;">
    <script>
    (function() {{
        const parentWin = window.parent || window;
        const parentDoc = parentWin.document;
        const NAV_LABELS = {nav_labels_js};
        const TAB_MAP = {tab_map_js};
        const iframeId = Math.random().toString(36);

        function wire() {{
            // 1. Wire Navigation
            parentDoc.querySelectorAll('a.dd-nav-tab[data-tab], a.dd-logo-link[data-tab]').forEach(link => {{
                if (link._wired === iframeId) return;
                link._wired = iframeId;
                link.addEventListener('click', function(e) {{
                    e.preventDefault();
                    const tabId = this.getAttribute('data-tab');
                    const localizedLabel = TAB_MAP[tabId];
                    const currentBtns = Array.from(parentDoc.querySelectorAll('button'));
                    const btn = currentBtns.find(b => b.textContent.trim() === localizedLabel);
                    if (btn) btn.click();
                }});
            }});

            // 2. Wire Language
            parentDoc.querySelectorAll('a.dd-lang-opt[data-lang]').forEach(link => {{
                if (link._wired === iframeId) return;
                link._wired = iframeId;
                link.addEventListener('click', function(e) {{
                    e.preventDefault();
                    const lang = this.getAttribute('data-lang').toUpperCase();
                    const currentBtns = Array.from(parentDoc.querySelectorAll('button'));
                    const btn = currentBtns.find(b => b.textContent.trim() === 'LOCALE_' + lang);
                    if (btn) btn.click();
                }});
            }});

            // 3. Wire Theme Mode
            parentDoc.querySelectorAll('a.dd-theme-opt[data-theme-mode]').forEach(link => {{
                if (link._wired === iframeId) return;
                link._wired = iframeId;
                link.addEventListener('click', function(e) {{
                    e.preventDefault();
                    const mode = this.getAttribute('data-theme-mode').toUpperCase();
                    parentDoc.cookie = "platform_theme_mode=" + mode.toLowerCase() + "; path=/; SameSite=Lax; max-age=31536000";
                    const currentBtns = Array.from(parentDoc.querySelectorAll('button'));
                    const btn = currentBtns.find(b => b.textContent.trim() === 'THEME_' + mode);
                    if (btn) btn.click();
                }});
            }});

            // 4. Wire Sign out
            parentDoc.querySelectorAll('a.dd-nav-signout[data-action="signout"]').forEach(link => {{
                if (link._wired === iframeId) return;
                link._wired = iframeId;
                link.addEventListener('click', function(e) {{
                    e.preventDefault();
                    const currentBtns = Array.from(parentDoc.querySelectorAll('button'));
                    const btn = currentBtns.find(b => b.textContent.trim() === 'ACTION_SIGNOUT');
                    if (btn) btn.click();
                }});
            }});
        }}

        // Initial wire
        setTimeout(wire, 150);

        // Guard MutationObserver registration across Streamlit reruns (coalesced via rAF)
        parentWin.__ddHeaderWire = wire;
        if (!window.__ddHeaderObserver && !parentWin.__ddHeaderObserver) {{
            let __ddWirePending = false;
            const scheduleWire = () => {{
                if (__ddWirePending) return;
                __ddWirePending = true;
                const raf = parentWin.requestAnimationFrame || window.requestAnimationFrame;
                if (typeof raf === 'function') {{
                    raf(() => {{ __ddWirePending = false; if (parentWin.__ddHeaderWire) parentWin.__ddHeaderWire(); }});
                }} else {{
                    setTimeout(() => {{ __ddWirePending = false; if (parentWin.__ddHeaderWire) parentWin.__ddHeaderWire(); }}, 50);
                }}
            }};
            const observer = new parentWin.MutationObserver(scheduleWire);
            observer.observe(parentDoc.body, {{childList: true, subtree: true}});
            window.__ddHeaderObserver = observer;
            parentWin.__ddHeaderObserver = observer;
        }}
    }})();
    </script>
    </div>
    """, height=0)


def render_header(
    user_name: Optional[str] = None,
    active_tab: str = "search",
    show_admin: bool = False,
    show_pipelines: bool = False
) -> None:
    """Render the application header with navigation, theme toggle, and locale toggle."""
    locale = get_current_locale()
    profile = get_active_brand_profile()
    theme_mode = get_theme_mode(profile)

    user_section = ""
    if user_name:
        sign_out_label = _html.escape(t("nav.sign_out"))
        user_section = (
            f'<span class="dd-nav-sep"></span>'
            f'<span class="dd-nav-user">{_html.escape(user_name)}</span>'
            f'<a href="#" data-action="signout" class="dd-nav-signout" title="{sign_out_label}">{sign_out_label}</a>'
        )

    def link(label: str, tab_id: str) -> str:
        active = "active" if active_tab == tab_id else ""
        aria_curr = ' aria-current="page"' if active_tab == tab_id else ""
        return f'<a href="#" data-tab="{tab_id}" class="dd-nav-tab {active}"{aria_curr}>{label}</a>'

    admin_link = link(t("nav.admin"), "admin") if show_admin else ""
    pipelines_link = link(t("nav.pipelines"), "pipelines") if show_pipelines else ""
    theme_toggle = _build_theme_toggle(theme_mode)
    lang_toggle = _build_lang_toggle(locale)
    aria_nav = _html.escape(t("nav.aria_main_navigation"))
    logo_aria = ' aria-current="page"' if active_tab == "search" else ""
    logo_html = _build_brand_logo_html(profile, locale)
    company_name = str(profile.get("company_name") or "").strip()
    brand_title_attr = f' title="{_html.escape(company_name)}"' if company_name else ""
    app_title = format_brand_title(t("common.app_title"), profile)

    st.html(f'''
<div class="dd-header" lang="{locale}" data-theme="{theme_mode}">
  <div class="dd-header-inner">
    <a href="#" data-tab="search" class="dd-logo-link"{logo_aria}{brand_title_attr}>
      {logo_html}
      <span class="dd-logo-text">{_html.escape(app_title)}</span>
      <span class="dd-pill">{t("common.beta")}</span>
    </a>
    <nav class="dd-nav" role="navigation" aria-label="{aria_nav}">
      {link(t("nav.search"), "search")}
      {link(t("nav.catalog"), "catalog")}
      {link(t("nav.glossary"), "glossary")}
      {link(t("nav.discovery"), "discovery")}
      {link(t("nav.health"), "health")}
      {pipelines_link}
      {admin_link}
      {theme_toggle}
      {lang_toggle}
      {user_section}
    </nav>
  </div>
</div>
''')

    tabs = ["search", "catalog", "glossary", "discovery", "health"]
    if show_pipelines:
        tabs.append("pipelines")
    if show_admin:
        tabs.append("admin")

    _render_proxy_buttons(tabs, show_sign_out=bool(user_name))
    try:
        should_persist_cookie = bool(
            st.session_state.get("_platform_theme_explicit")
            or st.session_state.get("_platform_theme_sync_cookie")
        )
    except Exception:
        should_persist_cookie = False
    nav_tab_label = t(f"nav.{active_tab}") if active_tab else ""
    full_page_title = f"{nav_tab_label} — {app_title}" if nav_tab_label else app_title
    _inject_wiring_js(
        tabs,
        theme_mode=theme_mode,
        locale=locale,
        page_title=full_page_title,
        persist_cookie=should_persist_cookie,
    )


def render_footer() -> None:
    """Render the standard application footer."""
    cache_ns = _html.escape(f"{CATALOG_CACHE}.{SCHEMA_CACHE}")
    st.markdown(f"""
    <div class="dd-footer">
      <div class="dd-footer-inner">
        <span>{t('footer.built_with')}</span>
        <span>{cache_ns}</span>
      </div>
    </div>
    """, unsafe_allow_html=True)
