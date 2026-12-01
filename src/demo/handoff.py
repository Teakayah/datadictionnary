"""Exchange the demo sign-in code with Portal over the private service URL."""

import os
from pathlib import Path
import re

import httpx

from src.demo.personas import DEMO_PERSONAS

SESSION_COOKIE = "dd_portal_session"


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
    return persona, table, session


def resolve_demo_session(session: str, portal_url: str) -> str | None:
    if not isinstance(session, str) or not re.fullmatch(r"demo-session-[A-Za-z0-9_-]{43}", session):
        return None
    data = _exchange(portal_url, "demo-session", {"session": session}) or {}
    persona = data.get("persona")
    return persona if isinstance(persona, str) and persona in DEMO_PERSONAS else None


def revoke_demo_session(session: str, portal_url: str) -> None:
    if re.fullmatch(r"demo-session-[A-Za-z0-9_-]{43}", session):
        _exchange(portal_url, "demo-session/logout", {"session": session})
