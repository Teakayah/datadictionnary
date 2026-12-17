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

## Browser search on the joint demo

Run from the Dictionary checkout with the development dependencies and Chromium installed.
For cold measurements, start fresh containers, wait for healthy services and leave both UIs unopened.
Use the same hostname for both URLs so the demo session cookie works across ports.

```powershell
python -m playwright install chromium
python scripts/performance/search_browser.py
```

The script signs in through the Portal mock API as Finance and opens Search directly.
It measures navigation to a visible input and Enter to a visible exact table name in milliseconds.
Dictionary waits for up to ten authorized suggestions before pressing Enter. The result timings exclude typing and the suggestion debounce.
A repeat run measures warmed services. The queries generate demo analytics.
Use `--check` to require input under 500 ms, first results under 250 ms and subsequent results under 150 ms.
Each run gives one sample per step. Compare several runs on the same hardware before drawing conclusions.

Add `--check-fragments` to verify that searches and pagination in both apps, plus Portal's tables filter, finish as Streamlit fragment reruns.
This uses the English joint demo with at least 26 Finance datasets. Single results that open a detail view and actions that change pages can still trigger a full rerun.
Use the same Streamlit version as the servers for this check. It reads completion events from the browser's Streamlit WebSocket.
Run without this flag for timing comparisons to avoid the overhead of decoding frames.

### Joint deployment CI

The joint deployment workflow runs five Chromium samples in fresh browser
contexts against the same running Compose services. The first sample also
checks fragment reruns and a Finance dashboard link with `--check-workspaces`.
Download `browser-search.json` and `service-performance.json` from the
`joint-deployment-reports` artifact. The browser report includes each sample
and its p50 and p95. Suggestion timings include the debounce and browser update.
With five samples, p95 is the slowest sample. The hosted workflow gates behavior
and event presence. Use `--check` on a stable runner to enforce the demo budgets
against p95 for input and submitted searches.

### Service telemetry

Portal and Dictionary write `platform.performance.v1` JSON events to stdout
through `platform-core`. They report operation, elapsed time, failure, item
count, and response bytes where measured. Query text, identities, table names,
tokens, and exception messages are excluded from these events.

Collect the events centrally with your existing internal container log
collector. Filter on `event = platform.performance.v1` and group by
`operation` and deployment environment. For an on-demand report from the
joint Compose stack, run this from the Dictionary checkout.

```bash
docker compose -f compose.joint-demo.yml logs --no-color dd-portal-ui dd-api dd-app |
  python scripts/performance/collect.py --output service-performance.json
```

The same collector script accepts prefixed Kubernetes logs on stdin. It emits
aggregates only. CI checks that events arrive from both services. Production
retention and dashboards depend on your cluster's internal log collector.

Roll out the updated shared package in both images. Deploy Dictionary API
before Portal so its bounded Workspace authorization endpoint is available
when Portal starts making the new requests.
