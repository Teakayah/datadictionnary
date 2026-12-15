# Synthetic service benchmark

Use the five matching testing branches and an isolated demo with the 2,400-table fixture. Run from the Dictionary checkout. The benchmark uses only loopback addresses and synthetic identities. It generates real demo audit and search events. Keep the output outside version control.

```powershell
python -m pip install httpx==0.28.1
docker compose -f compose.full-platform.yml up --build --wait --wait-timeout 600
python scripts/check_demo_links.py
python scripts/performance/benchmark.py --compose-demo --output "$env:TEMP/performance.json"
```

Compose uses plaintext demo connections. For an existing TLS fixture, supply a trusted bundle and the HTTPS ports in Dictionary, Portal, Table API and Admin order. Certificates must cover 127.0.0.1. Verify Redis TLS separately.

```powershell
python scripts/performance/benchmark.py --ca C:\demo\roots.pem --ports 8080 8000 8090 8011 --output "$env:TEMP/tls.json"
```

The default run warms one persistent HTTP client per caller and measures 200 requests for each path at 1, 10 and 50 concurrent callers. Each caller waits for a response before sending another request. The runner checks projected columns, denied access, the expected Finance dataset and three fresh healthy Admin panels. It stops on unexpected results, including 429s. Retry with a fresh fixture or lower request count if the demo quota has been consumed. Never increase production limits to run a benchmark.

For each case the JSON records status counts, body bytes, client connections, warmup maximum, nearest-rank p50/p95/p99 in ms and valid responses per second. A denied request counts as valid only for the expected dataset-specific 403. X-Cache describes Table API result caching. The harness cannot infer downstream connection counts, CPU or warehouse cost from endpoint timings. Record server CPU, memory, worker count and service telemetry separately. The recorded Git revisions refer to the local checkouts. Rebuild images before comparing revisions.

The joint verification workflow runs a short correctness sample and publishes performance.json alongside deployment evidence. Do not use shared CI runner latency as a release threshold. For controlled comparisons, alternate baseline and candidate on identical isolated hardware for three pairs. Compare median runs for each path. Use --case portal --concurrency 10 --seconds 60 for a sustained single case. For a cold test reset only the disposable fixture and record initial warmup separately. A new connection alone does not empty the service cache.

The synthetic query uses one projected column and a one-row page. The live Databricks route bypasses result caching. A direct SQL comparison needs a staging identity with equivalent grants, matching projection, page size, filters, ordering and warehouse state. Keep this benchmark separate from live traffic.

For the DuckDB evidence and status benchmark use a separate baseline folder containing trusted copies of table-data-api and data-platform-common. Install Table API's test dependencies first. The runner checks the expected event IDs and counts before timing each workload. It alternates revisions three times and uses in-memory Redis with empty or 96 pending changes.

```powershell
python scripts/performance/audit.py --baseline C:\bench\before
```
