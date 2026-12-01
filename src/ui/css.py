from __future__ import annotations
"""Design system CSS loader, brand profile consumer, and theme switcher.

Reads assets/design.css, assets/vis_dialog.css, and assets/fonts/fonts.css,
consumes the active brand profile from Portal (with zero-crash fallback),
and injects Light/Dark/System theme CSS custom properties + WCAG aria patch.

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
import copy
import logging
import os
import re
import time

import requests
import streamlit as st
import streamlit.components.v1 as components

log = logging.getLogger(__name__)

_ASSETS = Path(__file__).parent.parent.parent / "assets"
_FONTS_CSS_PATH = _ASSETS / "fonts" / "fonts.css"

DESIGN_CSS: str = (_ASSETS / "design.css").read_text(encoding="utf-8")
VIS_WIDE_CSS: str = "<style>\n" + (_ASSETS / "vis_dialog.css").read_text(encoding="utf-8") + "\n</style>"

_LOCAL_FONTS_CSS: str = (
    _FONTS_CSS_PATH.read_text(encoding="utf-8")
    if _FONTS_CSS_PATH.exists()
    else ""
)

_GOOGLE_FONTS_RE = re.compile(
    r"@import\s+url\([^)]*fonts\.googleapis\.com[^)]*\)\s*;?|"
    r"<link[^>]*fonts\.googleapis\.com[^>]*>",
    re.IGNORECASE,
)

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")

BRAND_TOKEN_KEYS: tuple[str, ...] = (
    "paper",
    "paper_deep",
    "paper_ink",
    "ink",
    "ink_90",
    "ink_80",
    "ink_60",
    "ink_40",
    "ink_20",
    "ink_10",
    "border_control",
    "accent",
    "accent_ink",
    "accent_wash",
    "forest",
    "forest_wash",
    "ochre",
    "ochre_wash",
    "deepblue",
    "deepblue_wash",
)

DEFAULT_LIGHT_TOKENS: dict[str, str] = {
    "paper": "#FAF7F0",
    "paper_deep": "#F2EDE1",
    "paper_ink": "#E8E1D0",
    "ink": "#14110C",
    "ink_90": "#2A2620",
    "ink_80": "#3D3830",
    "ink_60": "#6B645A",
    "ink_40": "#6E675C",
    "ink_20": "#C9C2B4",
    "ink_10": "#DCD6C8",
    "border_control": "#857D72",
    "accent": "#B8362A",
    "accent_ink": "#8C271E",
    "accent_wash": "#F3DFD9",
    "forest": "#3F5E3A",
    "forest_wash": "#E3E9DE",
    "ochre": "#9A6D1C",
    "ochre_wash": "#F0E5CC",
    "deepblue": "#2B4A6B",
    "deepblue_wash": "#DDE4EC",
}

DEFAULT_DARK_TOKENS: dict[str, str] = {
    "paper": "#161412",
    "paper_deep": "#201D19",
    "paper_ink": "#2D2923",
    "ink": "#F5F1E8",
    "ink_90": "#E5DFD3",
    "ink_80": "#D3CBBF",
    "ink_60": "#B2A99B",
    "ink_40": "#9E9587",
    "ink_20": "#474139",
    "ink_10": "#332E28",
    "border_control": "#8A8175",
    "accent": "#E36B5E",
    "accent_ink": "#F08C81",
    "accent_wash": "#3B201D",
    "forest": "#7FB377",
    "forest_wash": "#1F2E1D",
    "ochre": "#E0B256",
    "ochre_wash": "#332917",
    "deepblue": "#7FA6CC",
    "deepblue_wash": "#1D2A38",
}

DEFAULT_BRAND_PROFILE: dict = {
    "version": 1,
    "company_name": "Data Platform",
    "logo_url": "",
    "logo_alt_en": "Company logo",
    "logo_alt_fr": "Logo de l'entreprise",
    "default_theme_mode": "system",
    "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
    "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    "published_by": "system",
    "published_at": "",
}

_BRAND_CACHE_TTL_S = 60.0
_brand_profile_cache: dict[str, tuple[float, dict]] = {}

VALID_THEME_MODES: tuple[str, ...] = ("system", "light", "dark")


def clear_brand_profile_cache() -> None:
    """Clear the in-process brand profile TTL cache."""
    _brand_profile_cache.clear()


def _sanitize_tokens(raw_tokens: object, defaults: dict[str, str]) -> dict[str, str]:
    """Validate hex tokens against defaults so untrusted strings never enter CSS."""
    sanitized = dict(defaults)
    if not isinstance(raw_tokens, dict):
        return sanitized
    for key in BRAND_TOKEN_KEYS:
        val = raw_tokens.get(key)
        if isinstance(val, str) and _HEX_COLOR_RE.match(val.strip()):
            sanitized[key] = val.strip()
    return sanitized


def _sanitize_logo_url(raw_url: object, portal_base_url: str) -> str:
    """Allow safe relative or http(s) logo URLs; reject javascript:/data: payloads."""
    if not isinstance(raw_url, str):
        return ""
    url = raw_url.strip()
    if not url:
        return ""
    if url.startswith("/") and not url.startswith("//"):
        public_base = (
            os.getenv("PORTAL_PUBLIC_URL", "").strip()
            or os.getenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "").strip()
            or portal_base_url
        ).rstrip("/")
        return f"{public_base}{url}" if public_base else url
    lower = url.lower()
    if lower.startswith("https://") or lower.startswith("http://"):
        return url
    return ""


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
    """Fetch the active brand profile from Portal with short TTL cache and fallback."""
    portal_base_url = os.getenv("PORTAL_BASE_URL", "").strip().rstrip("/")
    if not portal_base_url:
        return copy.deepcopy(DEFAULT_BRAND_PROFILE)

    now = time.monotonic()
    cached = _brand_profile_cache.get(portal_base_url)
    if cached is not None and (now - cached[0]) < _BRAND_CACHE_TTL_S:
        return copy.deepcopy(cached[1])

    fallback = copy.deepcopy(DEFAULT_BRAND_PROFILE)
    try:
        resp = requests.get(f"{portal_base_url}/api/v1/brand/active", timeout=2.0)
        if resp.status_code != 200:
            log.warning("Brand profile fetch returned status %s; using defaults.", resp.status_code)
            _brand_profile_cache[portal_base_url] = (now, fallback)
            return copy.deepcopy(fallback)
        data = resp.json()
        if not isinstance(data, dict):
            _brand_profile_cache[portal_base_url] = (now, fallback)
            return copy.deepcopy(fallback)

        default_mode = str(data.get("default_theme_mode", "system") or "system").strip().lower()
        if default_mode not in VALID_THEME_MODES:
            default_mode = "system"

        profile = {
            "version": data.get("version", 1),
            "company_name": str(data.get("company_name") or DEFAULT_BRAND_PROFILE["company_name"]).strip(),
            "logo_url": _sanitize_logo_url(data.get("logo_url", ""), portal_base_url),
            "logo_alt_en": str(data.get("logo_alt_en") or DEFAULT_BRAND_PROFILE["logo_alt_en"]).strip(),
            "logo_alt_fr": str(data.get("logo_alt_fr") or DEFAULT_BRAND_PROFILE["logo_alt_fr"]).strip(),
            "default_theme_mode": default_mode,
            "light_tokens": _sanitize_tokens(data.get("light_tokens"), DEFAULT_LIGHT_TOKENS),
            "dark_tokens": _sanitize_tokens(data.get("dark_tokens"), DEFAULT_DARK_TOKENS),
            "published_by": str(data.get("published_by") or "system"),
            "published_at": str(data.get("published_at") or ""),
        }
        _brand_profile_cache[portal_base_url] = (now, profile)
        return copy.deepcopy(profile)
    except Exception as exc:
        log.warning("Could not fetch brand profile from Portal (%s); using defaults.", exc)
        _brand_profile_cache[portal_base_url] = (now, fallback)
        return copy.deepcopy(fallback)


def get_theme_mode(profile: dict | None = None) -> str:
    """Return the active theme mode ('system' | 'light' | 'dark')."""
    try:
        session_mode = st.session_state.get("theme_mode")
        if isinstance(session_mode, str) and session_mode.lower() in VALID_THEME_MODES:
            return session_mode.lower()
    except Exception:
        pass
    if profile:
        prof_mode = str(profile.get("default_theme_mode", "system") or "system").strip().lower()
        if prof_mode in VALID_THEME_MODES:
            return prof_mode
    return "system"


def set_theme_mode(mode: str) -> None:
    """Set the active theme mode in Streamlit session state."""
    norm = str(mode or "system").strip().lower()
    if norm in VALID_THEME_MODES:
        st.session_state["theme_mode"] = norm


def _format_css_vars(tokens: dict[str, str]) -> str:
    """Serialize a validated token dict into CSS custom property declarations."""
    lines = []
    for key in BRAND_TOKEN_KEYS:
        css_name = key.replace("_", "-")
        lines.append(f"    --{css_name}: {tokens[key]};")
    lines.append(f"    --paper-rgb: {_hex_to_rgb_triplet(tokens['paper'])};")
    lines.append(f"    --ink-subtle: {tokens['ink_40']};")
    return "\n".join(lines)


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


def build_brand_theme_css(profile: dict, theme_mode: str) -> str:
    """Build dynamic CSS custom properties for Light, Dark, or System mode."""
    light_tokens = _sanitize_tokens(profile.get("light_tokens"), DEFAULT_LIGHT_TOKENS)
    dark_tokens = _sanitize_tokens(profile.get("dark_tokens"), DEFAULT_DARK_TOKENS)
    light_vars = _format_css_vars(light_tokens)
    dark_vars = _format_css_vars(dark_tokens)

    if theme_mode == "dark":
        return f":root {{\n{dark_vars}\n{_DARK_SURFACE_OVERRIDES}}}\n"
    if theme_mode == "light":
        return f":root {{\n{light_vars}\n    color-scheme: light;\n}}\n"
    return (
        f":root {{\n{light_vars}\n    color-scheme: light dark;\n}}\n"
        f"@media (prefers-color-scheme: dark) {{\n"
        f"    :root {{\n{dark_vars}\n{_DARK_SURFACE_OVERRIDES}}}\n"
        f"}}\n"
    )


def _get_base_css() -> str:
    """Return base design CSS, stripping external Google Fonts when AIRGAPPED_MODE=true."""
    airgapped = os.getenv("AIRGAPPED_MODE", "false").strip().lower() == "true"
    if not airgapped:
        return DESIGN_CSS
    stripped = _GOOGLE_FONTS_RE.sub("", DESIGN_CSS)
    return f"{stripped}\n{_LOCAL_FONTS_CSS}"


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
        + "try{if(!win.__ddCssObserver){win.__ddCssObserver=new (win.MutationObserver)(function(ms){"
        "ms.forEach(function(m){"
        "if(m.type==='attributes'&&m.target&&m.target.nodeType===1){"
        "if(m.target.hasAttribute('aria-haspopup')){_p(m.target);}}"
        "m.addedNodes&&m.addedNodes.forEach(function(n){"
        "if(n.nodeType!==1)return;"
        "if(n.matches&&n.matches('div[aria-haspopup]'))_p(n);"
        "if(n.matches&&n.matches('button'))_pb(n);"
        "if(n.matches&&n.matches('[data-testid=\"stSelectbox\"] [data-baseweb=\"select\"] [value]'))_ps(n);"
        "n.querySelectorAll&&n.querySelectorAll('div[aria-haspopup]').forEach(_p);"
        "n.querySelectorAll&&n.querySelectorAll('button').forEach(_pb);"
        "n.querySelectorAll&&n.querySelectorAll('[data-testid=\"stSelectbox\"] [data-baseweb=\"select\"] [value]').forEach(_ps);"
        "});})"
        "});win.__ddCssObserver.observe(doc.body,{childList:true,subtree:true,"
        "attributes:true,attributeFilter:['aria-haspopup']});}"
        "}catch(e){}"
    )
    _polling_js = (
        "var ticks=0;var iv=win.setInterval(function(){"
        + _patch_now
        + "if(++ticks>=20)win.clearInterval(iv);},250);"
    )

    components.html(
        "<script>(function(){"
        "var win=window.parent;if(!win)return;"
        "var doc=win.document;if(!doc||!doc.body)return;"
        + _patch_now
        + _observer_js
        + _polling_js
        + "})();</script>",
        height=0,
    )
