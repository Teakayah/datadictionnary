"""Coverage gap tests for Data Dictionary redis_cache, demo handoff, and table_api_client UI branches."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from src.cache import redis_cache
from src.demo import handoff
from src.services import table_api_client


def test_redis_cache_kwargs_epoch_crud_and_ranked_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REDIS_PASSWORD", "sec")
    monkeypatch.setenv("REDIS_TLS_CA_FILE", "/tmp/ca.pem")
    kw = redis_cache._redis_kwargs()
    assert kw["password"] == "sec" and kw["ssl_ca_certs"] == "/tmp/ca.pem"

    # Fake sync redis + async redis clients
    class _FakeSyncRedis:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def incr(self, _k: str) -> int:
            if self.fail:
                raise RuntimeError("sync down")
            return 7

        def close(self) -> None:
            return None

    import types

    fake_sync_mod = types.SimpleNamespace(from_url=lambda _u, **_kw: _FakeSyncRedis(fail=False))
    monkeypatch.setitem(__import__("sys").modules, "redis", fake_sync_mod)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    assert redis_cache.bump_cache_epoch() == 7

    fake_sync_err = types.SimpleNamespace(from_url=lambda _u, **_kw: _FakeSyncRedis(fail=True))
    monkeypatch.setitem(__import__("sys").modules, "redis", fake_sync_err)
    local_epoch = redis_cache.bump_cache_epoch()
    assert local_epoch >= 1

    class _FakePipeline:
        def __init__(self, count: Any = "3", records: list[str] | None = None, fail: bool = False) -> None:
            self.count = count
            self.records = records or ['{"full_name": "a.b.c"}']
            self.fail = fail

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        def lindex(self, *_a):
            return None

        def lrange(self, *_a):
            return None

        async def execute(self):
            if self.fail:
                raise RuntimeError("pipe error")
            return self.count, self.records

    class _FakeAsyncClient:
        def __init__(self, *, fail: bool = False, count: Any = "3") -> None:
            self.fail = fail
            self.count = count

        async def get(self, key: str):
            if self.fail:
                raise RuntimeError("get error")
            if key == redis_cache._CACHE_EPOCH_KEY:
                return "9"
            return '{"ok": true}'

        async def setex(self, *_a):
            if self.fail:
                raise RuntimeError("set error")

        async def delete(self, *_a):
            if self.fail:
                raise RuntimeError("del error")

        def pipeline(self):
            return _FakePipeline(count=self.count, fail=self.fail)

    monkeypatch.setattr(redis_cache, "_client", _FakeAsyncClient())
    assert asyncio.run(redis_cache.get_cache_epoch()).startswith("9:")
    assert asyncio.run(redis_cache.get("k1")) == {"ok": True}
    asyncio.run(redis_cache.set("k1", {"a": 1}, ttl=60))
    asyncio.run(redis_cache.delete("k1"))
    page = asyncio.run(redis_cache.get_ranked_page("rank:k", 0, 5))
    assert page == {"total_count": 3, "results": [{"full_name": "a.b.c"}]}

    # Error resilience branches
    monkeypatch.setattr(redis_cache, "_client", _FakeAsyncClient(fail=True))
    assert asyncio.run(redis_cache.get_cache_epoch()).startswith("0:")
    assert asyncio.run(redis_cache.get("k1")) is None
    asyncio.run(redis_cache.set("k1", {"a": 1}))
    asyncio.run(redis_cache.delete("k1"))
    assert asyncio.run(redis_cache.get_ranked_page("rank:k", 0, 5)) is None
    monkeypatch.setattr(redis_cache, "_client", None)


def test_demo_handoff_secret_file_theme_sync_and_revoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file = tmp_path / "handoff.key"
    secret_file.write_text("S" * 40, encoding="utf-8")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.delenv("DD_DEMO_HANDOFF_SECRET", raising=False)
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET_FILE", str(secret_file))

    valid_session = "demo-session-" + ("A" * 43)
    valid_code = "B" * 43

    def _fake_post(url: str, json: dict[str, Any], **_kw: Any) -> httpx.Response:
        if url.endswith("/demo-handoff/redeem"):
            return httpx.Response(
                200,
                json={"persona": "finance", "table": "main.fin.gl", "session": valid_session, "theme_mode": "dark"},
                request=httpx.Request("POST", url),
            )
        if url.endswith("/demo-session"):
            return httpx.Response(200, json={"persona": "finance", "theme_mode": "light"}, request=httpx.Request("POST", url))
        if url.endswith("/demo-session/theme"):
            return httpx.Response(200, json={"theme_mode": json["theme_mode"]}, request=httpx.Request("POST", url))
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(handoff.httpx, "post", _fake_post)

    redeemed = handoff.redeem_demo_handoff(valid_code, "http://portal.local")
    assert redeemed == ("finance", "main.fin.gl", valid_session)
    assert handoff.pop_demo_session_theme(valid_session) == "dark"
    assert handoff.pop_demo_session_theme("") is None

    assert handoff.resolve_demo_session(valid_session, "http://portal.local") == "finance"
    assert handoff.sync_demo_theme_mode(valid_session, "dark", "http://portal.local") is True
    assert handoff.sync_demo_theme_mode("bad-session", "dark", "http://portal.local") is False
    handoff.revoke_demo_session(valid_session, "http://portal.local")

    # Guard & error paths
    assert handoff.redeem_demo_handoff("short", "http://portal.local") is None
    assert handoff._exchange("", "demo-session", {}) is None
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET_FILE", str(tmp_path / "missing.key"))
    assert handoff._exchange("http://portal.local", "demo-session", {}) is None


def test_table_api_section_deprecated_short_and_submit_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    def _post_ok(url: str, json: dict[str, Any], **_kw: Any) -> httpx.Response:
        if json["justification"].startswith("fail"):
            return httpx.Response(500, text="server error", request=httpx.Request("POST", url))
        return httpx.Response(201, json={"dataset_id": f"{json['catalog']}.{json['schema']}.{json['table']}"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", _post_ok)
    # Cover get_caller_table_api_token: generic auth_token allowed only in dev mock mode
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setattr(table_api_client.st, "session_state", {"auth_token": "plain-tok"})
    assert table_api_client.get_caller_table_api_token() == "plain-tok"
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    assert table_api_client.get_caller_table_api_token() is None
    monkeypatch.setattr(table_api_client.st, "session_state", {})
    assert table_api_client.get_caller_table_api_token() is None

    def _run_ui() -> None:
        from src.services.table_api_client import render_table_api_section

        render_table_api_section(
            "c.s.dep_tbl",
            published_map={
                "c.s.dep_tbl": {
                    "catalog_name": "c",
                    "schema_name": "s",
                    "table_name": "dep_tbl",
                    "deprecation_status": "deprecated",
                }
            },
            base_url="http://api.local",
        )
        # has_select=False renders nothing for unpublished table
        render_table_api_section("c.s.no_sel", published_map={}, has_select=False, base_url="http://api.local")
        # Request expander for unpublished table with SELECT
        render_table_api_section("c.s.req_tbl", published_map={}, has_select=True, columns=["id"], base_url="http://api.local")

    at = AppTest.from_function(_run_ui).run()
    assert not at.exception and len(at.expander) == 2

    # 1. Too short justification -> warning
    just = next(ti for ti in at.text_input if ti.key == "dd_api_just_c.s.req_tbl")
    just.set_value("abc")
    next(b for b in at.button if b.key == "dd_api_sub_c.s.req_tbl").click()
    at = at.run()
    assert at.warning

    # 2. Valid justification -> success
    just = next(ti for ti in at.text_input if ti.key == "dd_api_just_c.s.req_tbl")
    just.set_value("Need analytics API")
    next(b for b in at.button if b.key == "dd_api_sub_c.s.req_tbl").click()
    at = at.run()
    assert at.success

    # 3. Failing justification -> error
    just = next(ti for ti in at.text_input if ti.key == "dd_api_just_c.s.req_tbl")
    just.set_value("fail request here")
    next(b for b in at.button if b.key == "dd_api_sub_c.s.req_tbl").click()
    at = at.run()
    assert at.error
