"""Internationalisation (i18n) for the Data Dictionary.

Delegates locale catalog loading, parity assertions, and ``en-CA`` / ``fr-CA``
number/date formatting utilities to ``platform_ui.i18n`` while keeping all
existing Dictionary exports and signatures intact.

Public API:
    LOCALES       — dict of all loaded locale data, keyed by language code
    get_locale()  — detect preferred language from browser Accept-Language header
    t(key, **kw)  — look up a dotted i18n key in the active locale
    set_locale()  — persist a locale choice into session state
"""
from __future__ import annotations

import json as _json
import os
from pathlib import Path
import streamlit as st

from platform_ui.i18n import (
    DEFAULT_LOCALE,
    LocaleCatalog,
    SUPPORTED_LOCALES,
    assert_locale_parity,
    format_date_locale,
    format_number_locale,
)

_LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"


def _load_locales() -> dict:
    base = os.path.join(os.path.dirname(__file__), "..", "locale")
    result: dict = {}
    for lang in SUPPORTED_LOCALES:
        try:
            with open(os.path.join(base, f"{lang}.json"), encoding="utf-8") as f:
                result[lang] = _json.load(f)
        except Exception:
            result[lang] = {}
    return result


# Loaded once per process start — no caching decorator so restarts always
# pick up locale file changes without needing a cache-clear.
LOCALES: dict = _load_locales()
_CATALOG: LocaleCatalog = LocaleCatalog(_LOCALE_DIR)


def _lookup(d: dict, parts: list) -> str | None:
    if not parts or not isinstance(d, dict):
        return None
    for p in parts:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d if isinstance(d, str) else None


def get_locale() -> str:
    """Detect preferred locale from the browser Accept-Language header."""
    try:
        header = st.context.headers.get("Accept-Language", DEFAULT_LOCALE)
        primary = header.split(",")[0].split(";")[0].split("-")[0].strip().lower()
        return "fr" if primary == "fr" else DEFAULT_LOCALE
    except Exception:
        return DEFAULT_LOCALE


def get_current_locale() -> str:
    """Get the current active locale from session state, defaulting to English."""
    _ensure_locale()
    return st.session_state.get("locale", DEFAULT_LOCALE)


def _ensure_locale() -> None:
    if "locale" not in st.session_state:
        st.session_state["locale"] = get_locale()


def format_number(val: float) -> str:
    """Format a number according to the active locale via ``platform_ui.i18n``."""
    lang = get_current_locale()
    decimals = None if isinstance(val, (int, float)) else 2
    return format_number_locale(val, locale=lang, decimals=decimals)


def format_date(dt, format_type="long") -> str:
    """Format a datetime object according to the active locale."""
    if not dt:
        return ""

    if isinstance(dt, str):
        from datetime import datetime
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return dt

    if not hasattr(dt, "strftime"):
        return str(dt)

    _ensure_locale()
    lang = get_current_locale()

    month_key = str(dt.month)
    month_name = t(f"date.months.{month_key}")
    if month_name == f"date.months.{month_key}":
        return format_date_locale(dt, locale=lang)

    if format_type == "short":
        return t("date.short", day=f"{dt.day:02d}", month=month_name)
    time_str = dt.strftime(t("date.time_format"))
    return t("date.long", day=f"{dt.day:02d}", month=month_name, year=dt.year, time=time_str)


def t(key: str, **kwargs) -> str:
    """Look up a dotted key (e.g. 'nav.search') in the active locale."""
    lang = get_current_locale()

    # Pluralization support
    count_val = None
    for cv in ("count", "n"):
        if cv in kwargs and isinstance(kwargs[cv], (int, float)):
            count_val = kwargs[cv]
            break

    if count_val is not None:
        suffix = "zero" if count_val == 0 else "one" if count_val == 1 else "other"
        plural_key = f"{key}_{suffix}"
        parts = plural_key.split(".")
        val = _lookup(LOCALES.get(lang, {}), parts) or _lookup(LOCALES.get(DEFAULT_LOCALE, {}), parts)
        if val is not None:
            try:
                return val.format(**kwargs)
            except (KeyError, IndexError):
                pass

    parts = key.split(".")
    val = _lookup(LOCALES.get(lang, {}), parts) or _lookup(LOCALES.get(DEFAULT_LOCALE, {}), parts) or key
    try:
        return val.format(**kwargs) if kwargs else val
    except (KeyError, IndexError):
        return val


def set_locale(lang: str) -> None:
    """Persist locale choice; button click already triggers the rerun."""
    st.session_state["locale"] = lang


__all__ = [
    "DEFAULT_LOCALE",
    "LOCALES",
    "LocaleCatalog",
    "SUPPORTED_LOCALES",
    "assert_locale_parity",
    "format_date",
    "format_date_locale",
    "format_number",
    "format_number_locale",
    "get_current_locale",
    "get_locale",
    "set_locale",
    "t",
]
