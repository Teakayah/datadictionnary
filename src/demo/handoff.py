"""Exchange the demo sign-in code with Portal over the private service URL."""

import os
from pathlib import Path
import re

import httpx

from src.demo.personas import DEMO_PERSONAS

SESSION_COOKIE = "dd_portal_session"
_SESSION_PATTERN = re.compile(r"demo-session-[A-Za-z0-9_-]{43}")
_VALID_THEME_MODES = frozenset({"system", "light", "dark"})
_SESSION_THEMES: dict[str, str] = {}


def _remember_session_theme(session: str, data: dict) -> None:
    theme_mode = data.get("theme_mode")
    if isinstance(session, str) and session and isinstance(theme_mode, str) and theme_mode in _VALID_THEME_MODES:
        if len(_SESSION_THEMES) >= 256:
            _SESSION_THEMES.clear()
        _SESSION_THEMES[session] = theme_mode


def pop_demo_session_theme(session: str) -> str | None:
    """Return and clear any theme preference reported by Portal for ``session``."""
    if not isinstance(session, str) or not session:
        return None
    return _SESSION_THEMES.pop(session, None)


def _exchange(portal_url: str, path: str, payload: dict[str, str]) -> dict | None:
    if os.getenv("ENVIRONMENT", "").lower() != "development" or os.getenv("ENABLE_MOCK_AUTH", "").lower() != "true":
        return None
    if not portal_url:
        return None
    secret = os.getenv("DD_DEMO_HANDOFF_SECRET", "").strip()
    secret_path = os.getenv("DD_DEMO_HANDOFF_SECRET_FILE", "").strip()
    if not secret and secret_path:
        try:
            secret = Path(secret_path).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    if len(secret) < 32 or not secret.isascii():
        return None
    try:
        response = httpx.post(
            f"{portal_url.rstrip('/')}/api/v1/auth/{path}",
            json=payload,
            headers={"X-Demo-Handoff-Key": secret},
            timeout=5,
            trust_env=False,
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def redeem_demo_handoff(code: str, portal_url: str) -> tuple[str, str, str] | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        return None
    data = _exchange(portal_url, "demo-handoff/redeem", {"code": code}) or {}
    persona, table, session = data.get("persona"), data.get("table"), data.get("session", "")
    if (
        not isinstance(persona, str) or persona not in DEMO_PERSONAS
        or not isinstance(table, str) or not isinstance(session, str)
    ):
        return None
    _remember_session_theme(session, data)
    return persona, table, session


def resolve_demo_session(session: str, portal_url: str) -> str | None:
    if not isinstance(session, str) or not _SESSION_PATTERN.fullmatch(session):
        return None
    data = _exchange(portal_url, "demo-session", {"session": session}) or {}
    persona = data.get("persona")
    if isinstance(persona, str) and persona in DEMO_PERSONAS:
        _remember_session_theme(session, data)
        return persona
    return None


def sync_demo_theme_mode(session: str, theme_mode: str, portal_url: str) -> bool:
    """Persist Dictionary's theme selection onto Portal's active demo session user."""
    if not isinstance(session, str) or not _SESSION_PATTERN.fullmatch(session):
        return False
    norm = str(theme_mode or "").strip().lower()
    if norm not in _VALID_THEME_MODES or not portal_url:
        return False
    data = _exchange(portal_url, "demo-session/theme", {"session": session, "theme_mode": norm})
    return bool(isinstance(data, dict) and data.get("theme_mode") == norm)


def revoke_demo_session(session: str, portal_url: str) -> None:
    if _SESSION_PATTERN.fullmatch(session):
        _SESSION_THEMES.pop(session, None)
        _exchange(portal_url, "demo-session/logout", {"session": session})
