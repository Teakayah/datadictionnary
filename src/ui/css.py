from __future__ import annotations
"""Design system CSS loader, brand profile consumer, and theme switcher.

Delegates editorial Light/Dark tokens, WCAG 2.1 AA contrast helpers, Portal
brand profile fetching (via ``httpx``), and air-gapped font stacks to
``platform_ui``, while preserving Dictionary's existing stylesheet and public API.

Public API:
    DESIGN_CSS                 — full design-system stylesheet as a plain CSS string
    VIS_WIDE_CSS               — dialog-sizing override block as a <style> string
    DEFAULT_BRAND_PROFILE      — default editorial brand profile
    get_active_brand_profile() — fetch & cache active brand profile from Portal
    clear_brand_profile_cache()— clear brand profile cache (useful in tests)
    get_theme_mode()           — active theme mode ('system' | 'light' | 'dark')
    set_theme_mode()           — persist theme mode to session state
    build_brand_theme_css()    — generate CSS custom properties for active brand/theme
    render_css()               — inject CSS + brand theme + WCAG aria patch
"""

from pathlib import Path
from functools import lru_cache
import copy
import logging
import os
import re

import streamlit as st
import streamlit.components.v1 as components

from platform_ui.theme import (
    BrandProfileClient,
    DEFAULT_BRAND_PROFILE as _PLATFORM_DEFAULT_BRAND_PROFILE,
    FONTS_CSS_PATH as _PLATFORM_FONTS_CSS_PATH,
    ThemePreferences,
    build_theme_css as _platform_build_theme_css,
    get_theme_mode as _platform_get_theme_mode,
    is_airgapped_mode,
    set_theme_mode as _platform_set_theme_mode,
)
from platform_ui.tokens import (
    ALLOWED_THEME_MODES,
    DEFAULT_DARK_TOKENS,
    DEFAULT_LIGHT_TOKENS,
    THEME_SELECTOR_MODES,
    TOKEN_KEYS,
    contrast_ratio,
    normalize_tokens,
    relative_luminance,
    sanitize_logo_url,
    validate_palette_contrast,
)

log = logging.getLogger(__name__)

_ASSETS = Path(__file__).parent.parent.parent / "assets"
_LOCAL_FONTS_PATH = _ASSETS / "fonts" / "fonts.css"

DESIGN_CSS: str = (_ASSETS / "design.css").read_text(encoding="utf-8")
VIS_WIDE_CSS: str = "<style>\n" + (_ASSETS / "vis_dialog.css").read_text(encoding="utf-8") + "\n</style>"

_LOCAL_FONTS_CSS: str = (
    _PLATFORM_FONTS_CSS_PATH.read_text(encoding="utf-8")
    if _PLATFORM_FONTS_CSS_PATH.exists()
    else (_LOCAL_FONTS_PATH.read_text(encoding="utf-8") if _LOCAL_FONTS_PATH.exists() else "")
)

_GOOGLE_FONTS_RE = re.compile(
    r"@import\s+url\([^)]*fonts\.googleapis\.com[^)]*\)\s*;?|"
    r"<link[^>]*fonts\.googleapis\.com[^>]*>",
    re.IGNORECASE,
)

_STYLE_WRAPPER_RE = re.compile(r"^<style[^>]*>\s*|\s*</style>$", re.IGNORECASE)

BRAND_TOKEN_KEYS: tuple[str, ...] = TOKEN_KEYS
VALID_THEME_MODES: tuple[str, ...] = ALLOWED_THEME_MODES
DEFAULT_BRAND_PROFILE: dict = copy.deepcopy(_PLATFORM_DEFAULT_BRAND_PROFILE)

_BRAND_CACHE_TTL_S = 60.0
_brand_clients: dict[str, BrandProfileClient] = {}


def clear_brand_profile_cache() -> None:
    """Clear the in-process brand profile TTL cache."""
    _brand_clients.clear()


def _sanitize_tokens(raw_tokens: object, defaults: dict[str, str]) -> dict[str, str]:
    """Validate hex tokens against defaults using ``platform_ui.tokens.normalize_tokens``."""
    if not isinstance(raw_tokens, dict):
        return dict(defaults)
    filtered = {k: v for k, v in raw_tokens.items() if k in BRAND_TOKEN_KEYS}
    try:
        return normalize_tokens(filtered, defaults)
    except ValueError:
        sanitized = dict(defaults)
        for key, val in filtered.items():
            try:
                sanitized[key] = normalize_tokens({key: val}, defaults)[key]
            except ValueError:
                continue
        return sanitized


def _sanitize_logo_url(raw_url: object, portal_base_url: str) -> str:
    """Allow safe relative or http(s) logo URLs; resolve Portal-relative paths."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        return ""
    try:
        url = sanitize_logo_url(raw_url)
    except ValueError:
        return ""
    if url == "/logo-mark.svg":
        return url
    if url.startswith("/"):
        public_base = (
            os.getenv("PORTAL_PUBLIC_URL", "").strip()
            or os.getenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "").strip()
            or portal_base_url
        ).rstrip("/")
        return f"{public_base}{url}" if public_base else url
    return url


def _hex_to_rgb_triplet(hex_color: str, fallback: str = "250, 247, 240") -> str:
    """Convert #RGB or #RRGGBB hex color into 'R, G, B' string for rgba()."""
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) >= 6:
        try:
            return f"{int(s[0:2], 16)}, {int(s[2:4], 16)}, {int(s[4:6], 16)}"
        except ValueError:
            return fallback
    return fallback


def get_active_brand_profile() -> dict:
    """Fetch the active brand profile from Portal via ``platform_ui.BrandProfileClient``."""
    portal_base_url = os.getenv("PORTAL_BASE_URL", "").strip().rstrip("/")
    if not portal_base_url:
        return copy.deepcopy(DEFAULT_BRAND_PROFILE)

    client = _brand_clients.get(portal_base_url)
    if client is None:
        client = BrandProfileClient(
            portal_base_url,
            ttl_seconds=_BRAND_CACHE_TTL_S,
            timeout_seconds=2.0,
        )
        _brand_clients[portal_base_url] = client

    profile = copy.deepcopy(client.get_active_profile())
    profile["logo_url"] = _sanitize_logo_url(profile.get("logo_url", ""), portal_base_url)
    return profile


def get_theme_mode(
    profile: dict | None = None,
    *,
    preferences: ThemePreferences | None = None,
) -> str:
    """Return the active theme mode ('light' | 'dark', plus legacy 'system' if stored)."""
    default_mode = "light"
    if profile:
        prof_mode = str(profile.get("default_theme_mode", "light") or "light").strip().lower()
        if prof_mode in VALID_THEME_MODES:
            default_mode = prof_mode

    try:
        resolved = _platform_get_theme_mode(default_mode, preferences=preferences)
        st.session_state["theme_mode"] = resolved
        return resolved
    except Exception:
        return default_mode


def set_theme_mode(
    mode: str,
    *,
    preferences: ThemePreferences | None = None,
) -> None:
    """Set the active theme mode in Streamlit session state (and optional preference store)."""
    norm = str(mode or "light").strip().lower()
    if norm in VALID_THEME_MODES:
        _platform_set_theme_mode(norm, preferences=preferences)
        st.session_state["theme_mode"] = norm
        if preferences is None:
            try:
                shared_session = str(st.session_state.get("_dd_demo_shared_session") or "")
                portal_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip()
                if shared_session and portal_url:
                    from src.demo.handoff import sync_demo_theme_mode  # noqa: PLC0415

                    sync_demo_theme_mode(shared_session, norm, portal_url)
            except Exception:
                pass


def _format_extra_css_vars(tokens: dict[str, str]) -> str:
    """Serialize Dictionary-specific derived CSS custom properties."""
    return (
        f"    --paper-rgb: {_hex_to_rgb_triplet(tokens['paper'])};\n"
        f"    --ink-subtle: {tokens['ink_40']};"
    )


_DARK_SURFACE_OVERRIDES = """
    color-scheme: dark;
}
.stTextInput input,
.stTextArea textarea,
[data-testid="stSelectbox"] > div > div,
[data-testid="stMultiSelect"] > div > div {
    border-color: var(--border-control) !important;
    background: var(--paper-deep) !important;
    color: var(--ink) !important;
}
[data-testid="stDialog"] [role="dialog"] {
    background: var(--paper) !important;
    color: var(--ink) !important;
    border: 1px solid var(--ink-20) !important;
"""


@lru_cache(maxsize=16)
def _cached_brand_theme_css(
    theme_mode: str,
    airgapped: bool,
    light_items: tuple[tuple[str, str], ...],
    dark_items: tuple[tuple[str, str], ...],
) -> str:
    light_tokens = dict(light_items)
    dark_tokens = dict(dark_items)
    sanitized_profile = {
        **DEFAULT_BRAND_PROFILE,
        "light_tokens": light_tokens,
        "dark_tokens": dark_tokens,
    }
    platform_css = _platform_build_theme_css(
        sanitized_profile,
        theme_mode=theme_mode,
        airgapped=airgapped,
    )
    platform_css = _STYLE_WRAPPER_RE.sub("", platform_css)

    light_extra = _format_extra_css_vars(light_tokens)
    dark_extra = _format_extra_css_vars(dark_tokens)

    if theme_mode == "dark":
        extra_css = (
            f":root, :root[data-theme=\"dark\"] {{\n{dark_extra}\n{_DARK_SURFACE_OVERRIDES}}}\n"
            f":root[data-theme=\"light\"] {{\n{light_extra}\n    color-scheme: light;\n}}\n"
        )
    elif theme_mode == "light":
        extra_css = (
            f":root, :root[data-theme=\"light\"] {{\n{light_extra}\n    color-scheme: light;\n}}\n"
            f":root[data-theme=\"dark\"] {{\n{dark_extra}\n{_DARK_SURFACE_OVERRIDES}}}\n"
        )
    else:
        extra_css = (
            f":root {{\n{light_extra}\n    color-scheme: light dark;\n}}\n"
            f"@media (prefers-color-scheme: dark) {{\n"
            f"    :root {{\n{dark_extra}\n{_DARK_SURFACE_OVERRIDES}}}\n"
            f"}}\n"
        )

    return f"{platform_css}\n{extra_css}"


def build_brand_theme_css(profile: dict, theme_mode: str) -> str:
    """Build dynamic CSS custom properties for Light, Dark, or System mode via ``platform_ui``."""
    light_tokens = _sanitize_tokens(profile.get("light_tokens"), DEFAULT_LIGHT_TOKENS)
    dark_tokens = _sanitize_tokens(profile.get("dark_tokens"), DEFAULT_DARK_TOKENS)
    return _cached_brand_theme_css(
        theme_mode,
        is_airgapped_mode(),
        tuple(sorted(light_tokens.items())),
        tuple(sorted(dark_tokens.items())),
    )


@lru_cache(maxsize=4)
def _cached_base_css(airgapped: bool) -> str:
    if not airgapped:
        return DESIGN_CSS
    stripped = _GOOGLE_FONTS_RE.sub("", DESIGN_CSS)
    return f"{stripped}\n{_LOCAL_FONTS_CSS}"


def _get_base_css() -> str:
    """Return base design CSS, stripping external Google Fonts when AIRGAPPED_MODE=true."""
    return _cached_base_css(is_airgapped_mode())


def render_css() -> None:
    """Inject the design-system stylesheet, brand/theme tokens, and WCAG aria patch."""
    base_css = _get_base_css()
    profile = get_active_brand_profile()
    theme_mode = get_theme_mode(profile)
    brand_css = build_brand_theme_css(profile, theme_mode)

    st.markdown(f"<style>{base_css}\n{brand_css}</style>", unsafe_allow_html=True)

    _patch_now = (
        "doc.querySelectorAll('div[aria-haspopup]').forEach(function(el){"
        "if(!el.getAttribute('role')){el.setAttribute('role','combobox');}"
        "if(!el.getAttribute('aria-label')){"
        "var hdr=el.closest('[role=\"columnheader\"]')||el.parentElement;"
        "var txt=hdr?(hdr.innerText||hdr.textContent||'').split('\\n')[0].trim():'';"
        "el.setAttribute('aria-label',txt||'Column options');}});"
        "doc.querySelectorAll('button:not([aria-label])').forEach(function(btn){"
        "var tt=btn.querySelector('[data-testid=\"stTooltipHoverTarget\"]');"
        "if(tt&&tt.title){btn.setAttribute('aria-label',tt.title);}"
        "});"
        "doc.querySelectorAll('[data-testid=\"stSelectbox\"] [data-baseweb=\"select\"] [value]').forEach(function(val){"
        "if(val._ddSelWired)return;val._ddSelWired=true;"
        "val.addEventListener('mousedown',function(e){e.stopPropagation();},true);"
        "val.addEventListener('click',function(e){"
        "var s=win.getSelection?win.getSelection().toString():'';"
        "if(s&&s.length>0){e.stopPropagation();return;}"
        "var sel=val.closest('[data-baseweb=\"select\"]');"
        "var inp=sel?sel.querySelector('input'):null;"
        "if(inp){inp.focus();}},true);"
        "});"
    )

    _patch_el = (
        "function _p(el){"
        "if(!el.getAttribute('role')){el.setAttribute('role','combobox');}"
        "if(!el.getAttribute('aria-label')){"
        "var hdr=el.closest('[role=\"columnheader\"]')||el.parentElement;"
        "var txt=hdr?(hdr.innerText||hdr.textContent||'').split('\\n')[0].trim():'';"
        "el.setAttribute('aria-label',txt||'Column options');}}"
    )
    _patch_btn_el = (
        "function _pb(btn){"
        "if(!btn.getAttribute('aria-label')){"
        "var tt=btn.querySelector('[data-testid=\"stTooltipHoverTarget\"]');"
        "if(tt&&tt.title){btn.setAttribute('aria-label',tt.title);}"
        "}}"
    )
    _patch_sel_el = (
        "function _ps(val){"
        "if(val._ddSelWired)return;val._ddSelWired=true;"
        "val.addEventListener('mousedown',function(e){e.stopPropagation();},true);"
        "val.addEventListener('click',function(e){"
        "var s=win.getSelection?win.getSelection().toString():'';"
        "if(s&&s.length>0){e.stopPropagation();return;}"
        "var sel=val.closest('[data-baseweb=\"select\"]');"
        "var inp=sel?sel.querySelector('input'):null;"
        "if(inp){inp.focus();}},true);"
        "}"
    )
    _observer_js = (
        _patch_el
        + _patch_btn_el
        + _patch_sel_el
        + "try{if(!win.__ddCssObserver){"
        "var __ddCssPending=false;"
        "var _runCssPatch=function(){__ddCssPending=false;"
        "doc.querySelectorAll('div[aria-haspopup]').forEach(_p);"
        "doc.querySelectorAll('button:not([aria-label])').forEach(_pb);"
        "doc.querySelectorAll('[data-testid=\"stSelectbox\"] [data-baseweb=\"select\"] [value]').forEach(_ps);};"
        "var _scheduleCssPatch=function(){if(__ddCssPending)return;__ddCssPending=true;"
        "if(typeof win.requestAnimationFrame==='function'){win.requestAnimationFrame(_runCssPatch);}"
        "else{win.setTimeout(_runCssPatch,50);}};"
        "win.__ddCssObserver=new (win.MutationObserver)(function(ms){"
        "for(var i=0;i<ms.length;i++){var m=ms[i];"
        "if((m.addedNodes&&m.addedNodes.length)||m.type==='attributes'){_scheduleCssPatch();break;}}"
        "});win.__ddCssObserver.observe(doc.body,{childList:true,subtree:true,"
        "attributes:true,attributeFilter:['aria-haspopup']});}"
        "}catch(e){}"
    )

    components.html(
        "<script>(function(){"
        "var win=window.parent;if(!win)return;"
        "var doc=win.document;if(!doc||!doc.body)return;"
        + _patch_now
        + _observer_js
        + "})();</script>",
        height=0,
    )


__all__ = [
    "BRAND_TOKEN_KEYS",
    "DEFAULT_BRAND_PROFILE",
    "DEFAULT_DARK_TOKENS",
    "DEFAULT_LIGHT_TOKENS",
    "DESIGN_CSS",
    "THEME_SELECTOR_MODES",
    "VALID_THEME_MODES",
    "VIS_WIDE_CSS",
    "build_brand_theme_css",
    "clear_brand_profile_cache",
    "contrast_ratio",
    "get_active_brand_profile",
    "get_theme_mode",
    "is_airgapped_mode",
    "relative_luminance",
    "render_css",
    "set_theme_mode",
    "validate_palette_contrast",
]
