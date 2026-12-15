"""Bounded synthetic benchmark against four local services. Never record response bodies."""

import argparse
import asyncio
import json
import math
import os
import ssl
import subprocess
import time
from collections import Counter
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
QUERY = "/api/v1/tables/prod_catalog/finance/gl_transactions/query"
# Ports are supplied in Dictionary, Portal, Table API, Admin order.
CASES = {
    "overview": (3, "/api/v1/console/overview?env=development", "mock-ops-viewer"),
    "dictionary": (0, "/api/v1/search/datasets?q=Encumbrances", "mock-finance"),
    "portal": (1, "/api/v1/portal/search?q=Encumbrances", "mock-finance"),
    "query": (2, QUERY, "mock-human-finance"),
    "denied": (2, QUERY, "mock-human-denied"),
}


def valid(name, response):
    if name == "denied":
        return response.status_code == 403 and response.json()["detail"] == (
            "Caller Entra ID groups are not authorized for dataset 'prod_catalog.finance.gl_transactions'"
        )
    if response.status_code != 200:
        return False
    body = response.json()
    if name == "overview":
        services = body["services"]
        return {s["service"] for s in services} == {"portal", "dictionary_api", "table_data_api"} and all(
            s["status"] == "healthy" and not s["stale"] for s in services
        )
    if name == "query":
        return len(body["rows"]) == 1 and set(body["rows"][0]) == {"amount"}
    key = "tables" if name == "portal" else "results"
    return any(r["full_name"] == "research_org.finance.encumbrances" for r in body[key])


async def measure(name, origin, context, concurrency, count, seconds=0):
    _, path, token = CASES[name]
    opened = 0

    async def trace(event, info):
        nonlocal opened
        if event == "connection.connect_tcp.complete":
            opened += 1

    async def call(client):
        start = time.perf_counter()
        try:
            query = path == QUERY
            response = await client.request(
                "POST" if query else "GET", origin + path,
                headers={"Authorization": "Bearer " + token},
                json={"columns": ["amount"], "page_size": 1} if query else None,
                extensions={"trace": trace},
            )
            elapsed = 1000 * (time.perf_counter() - start)
            ok = valid(name, response)
            return (str(response.status_code), ok, elapsed, len(response.content), response.headers.get("x-cache"))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
            return (type(exc).__name__, False, None, 0, None)

    async with AsyncExitStack() as stack:
        sessions = [
            await stack.enter_async_context(httpx.AsyncClient(verify=context, trust_env=False, timeout=20))
            for _ in range(concurrency)
        ]
        first = await asyncio.gather(*(call(c) for c in sessions))
        if not all(row[1] for row in first):
            raise RuntimeError(f"{name} warmup failed: {Counter(row[0] for row in first)}")
        initial_connections = opened

        async def lane(client, n):
            rows = []
            while (time.perf_counter() < start + seconds if seconds else len(rows) < n):
                row = await call(client)
                rows.append(row)
                if not row[1]:
                    break
            return rows

        start = time.perf_counter()
        batches = await asyncio.gather(*(
            lane(c, len(range(i, count, concurrency))) for i, c in enumerate(sessions)
        ))
        duration = time.perf_counter() - start
    rows = [r for batch in batches for r in batch]
    times = sorted(r[2] for r in rows if r[1])
    return {
        "case": name, "concurrency": concurrency, "seconds": round(duration, 4),
        "statuses": dict(Counter(r[0] for r in rows)), "errors": len(rows) - len(times),
        "cache": dict(Counter(r[4] for r in rows if r[4])), "bytes": sum(r[3] for r in rows),
        "warmup_connections": initial_connections, "new_connections": opened - initial_connections,
        "warmup_max_ms": round(max(r[2] for r in first), 2),
        "ok_per_second": round(len(times) / duration, 2),
        **{f"p{p}_ms": round(times[math.ceil(len(times) * p / 100) - 1], 2) if times else None
           for p in (50, 95, 99)},
    }


def revisions():
    result = {}
    for repo in [ROOT, *(ROOT.parent / n for n in ("data-platform-common", "dataportal", "table-data-api", "admin-console"))]:
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
        result[repo.name] = head.stdout.strip() or "unknown"
    return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument("--ca", type=Path, help="CA bundle for local HTTPS services")
    transport.add_argument("--compose-demo", action="store_true", help="Plaintext loopback demo only")
    parser.add_argument("--ports", nargs=4, type=int, default=[8080, 8000, 8090, 8011])
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 10, 50])
    parser.add_argument("--requests", type=int, default=200, help="Measured requests per case and level")
    parser.add_argument("--seconds", type=int, default=0, help="Timed mode on an isolated runner")
    parser.add_argument("--case", choices=list(CASES), action="append")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (1 <= min(args.concurrency) <= max(args.concurrency) <= min(args.requests, 50)
            and args.requests <= 10000 and 0 <= args.seconds <= 120 and all(1 <= p <= 65535 for p in args.ports)):
        parser.error("Use 1–50 clients, 1–10000 requests (at least one per client), 0–120 seconds, valid ports")
    scheme = "https" if args.ca else "http"
    context = ssl.create_default_context(cafile=args.ca) if args.ca else True
    report = {"revisions": revisions(), "transport": scheme, "client_cpus": os.cpu_count(), "results": []}
    for name in args.case or CASES:
        port = args.ports[CASES[name][0]]
        for n in args.concurrency:
            row = await measure(name, f"{scheme}://127.0.0.1:{port}", context, n, args.requests, args.seconds)
            print(json.dumps(row), flush=True)
            report["results"].append(row)
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            if row["errors"]:
                raise SystemExit("Unexpected response. Inspect statuses and the fixture before continuing.")


if __name__ == "__main__":
    asyncio.run(main())
