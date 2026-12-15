"""Benchmark correctness gates must reject plausible but incorrect responses."""

import asyncio

import httpx
import pytest

from scripts.performance import benchmark


@pytest.mark.parametrize("name,body", [
    ("portal", {"tables": []}),
    ("dictionary", {"results": [{"full_name": "other.table.name"}]}),
    ("overview", {"services": []}),
    ("query", {"rows": [{"amount": 1, "extra": 2}]}),
    ("denied", {"rows": []}),
])
def test_rejects_incorrect_success(name, body):
    assert not benchmark.valid(name, httpx.Response(200, json=body))


def test_measures_exact_request_count_and_rejects_throttling(monkeypatch):
    calls = []
    original = httpx.AsyncClient

    def reply(request):
        calls.append(request.url.path)
        return httpx.Response(429 if len(calls) == 7 else 403, json={
            "detail": "Caller Entra ID groups are not authorized for dataset 'prod_catalog.finance.gl_transactions'"
        })

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(reply)))
    result = asyncio.run(benchmark.measure("denied", "https://test.invalid", True, 2, 5))
    assert len(calls) == 7  # One warmup per client.
    assert result["errors"] == 1
    assert result["statuses"] == {"403": 4, "429": 1}
