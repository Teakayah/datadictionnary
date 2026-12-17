# Testing branch performance review

Local synthetic data, one Uvicorn process per application and TLS Redis on loopback. Each number is the median of three short runs of 200 measured requests per case and concurrency level with one persistent client per caller. All 18,000 measured requests returned expected responses. The harness checked the Finance match, one-column projection and fresh Admin panels. During the cycle the denial check was tightened to require the dataset-specific reason.

| Code | Baseline | Reviewed branch after changes |
| --- | --- | --- |
| Shared platform | 8393f48 | 983bb52 |
| Portal | 12f794c | 8c2c82c |
| Admin | 93279fe | b266d5e |
| Table API | 0919de9 | 38a2d6e |
| Dictionary | 45cc712 | 82e6a6c |

Benchmark runs used working copies during integration. The reviewed revisions also include CI, lint, tests and Streamlit adapter changes. This exercise measured API calls only. The separate staging run should pin deployed image digests, run longer steady loads, and record CPU, memory, server connection counts and replica behavior.

| Case | Callers | Before p95 ms | After p95 ms | Before requests/s | After requests/s |
| --- | ---: | ---: | ---: | ---: | ---: |
| overview | 1 | 21.29 | 14.04 | 51.47 | 80.43 |
| overview | 10 | 166.1 | 144.7 | 72.69 | 85.83 |
| overview | 50 | 736.67 | 663.29 | 75.01 | 83.45 |
| dictionary | 1 | 1.74 | 1.76 | 646.18 | 641.89 |
| dictionary | 10 | 10.76 | 10.7 | 1239.44 | 1297.43 |
| dictionary | 50 | 43.17 | 44.17 | 1446.31 | 1469.25 |
| portal | 1 | 4.88 | 4.49 | 215.85 | 266.81 |
| portal | 10 | 47.19 | 37.42 | 237.98 | 380.72 |
| portal | 50 | 258.37 | 178.51 | 227.03 | 343.43 |
| query | 1 | 5.78 | 3.86 | 218.44 | 279.89 |
| query | 10 | 30.45 | 30.16 | 389.52 | 448.16 |
| query | 50 | 146.67 | 132.21 | 382.47 | 468.21 |
| denied | 1 | 2.62 | 2.54 | 428.15 | 493.71 |
| denied | 10 | 16.24 | 16.0 | 749.89 | 755.63 |
| denied | 50 | 80.01 | 95.36 | 712.1 | 723.37 |

Portal search met the provisional 20% latency improvement goal at 50 callers. The permitted synthetic query met the 20% throughput goal. Admin improved at 50 callers but missed its 30% latency goal. The original shared monitoring pool regressed under load and was replaced with per-service connection limits and bounded admission.

Denied-query p95 increased in the short integrated runs. An isolated follow-up used 50 callers with 2,000 requests per run, three runs per revision and alternating order. All 12,000 calls returned the expected dataset-specific 403. Median p95 changed from 98.81 to 96.79 ms and throughput from 709 to 730 responses/s. Retain the integrated denial path for monitoring.

## Audit benchmark

The independent rerun of audit.py used in-memory Redis and a six-column DuckDB snapshot. Pending means 32 replacements, 32 inserts and 32 tombstones. The lookup and metrics checks asserted matching evidence and counts.

| Rows / overlay / operation | Before ms | After ms | Speedup |
| --- | ---: | ---: | ---: |
| 1000/empty/lookup | 1.22 | 0.33 | 3.7× |
| 1000/empty/metrics | 2.46 | 1.40 | 1.8× |
| 1000/pending/lookup | 1.42 | 0.90 | 1.6× |
| 1000/pending/metrics | 2.65 | 2.43 | 1.1× |
| 10000/empty/lookup | 11.65 | 0.40 | 28.8× |
| 10000/empty/metrics | 12.40 | 1.39 | 8.9× |
| 10000/pending/lookup | 11.73 | 1.14 | 10.3× |
| 10000/pending/metrics | 12.50 | 2.61 | 4.8× |
| 100000/empty/lookup | 123.72 | 0.94 | 131.1× |
| 100000/empty/metrics | 116.88 | 1.42 | 82.3× |
| 100000/pending/lookup | 124.40 | 3.60 | 34.6× |
| 100000/pending/metrics | 117.22 | 4.73 | 24.8× |

The real Databricks route still bypasses the result cache to preserve caller authorization. No direct warehouse versus API conclusion follows from synthetic cache hits. These results do not measure browser rendering, production Entra authentication or horizontal scaling. Reproduction instructions are in [the benchmark guide](README.md).

## Paired browser search on the 2,400-table demo

Five fresh Chromium contexts signed in as Finance against the same local
services. The UIs ran locally with loopback HTTPS APIs and TLS Redis. The
first sample exercised fragment reruns, pagination, keyboard navigation,
and the Finance Workspace link. With five samples, p95 is the slowest result.

| Metric | Portal p50 / p95 (ms) | Dictionary p50 / p95 (ms) |
| --- | ---: | ---: |
| Search input visible | 266 / 572 | 271 / 388 |
| First search | 64 / 111 | 81 / 107 |
| Second search | 81 / 86 | 84 / 91 |
| Repeat search | 57 / 82 | 69 / 92 |
| First suggestion list | | 228 / 240 |

Submitted searches met the demo budgets. Portal exceeded the 500 ms
input target on the first visit. Suggestion timing includes the debounce.
The Finance Workspace requested 10 names and received 379 bytes. The
same persona's full catalog contained 706 tables and returned 260,930 bytes.

### Catalog scale follow-up

The 10,000- and 50,000-table snapshots retained the 2,400 original tables
and added distinct names with copies of the original columns, grants, and
quality metadata. Each size used fresh local services and five Finance browser
contexts. Pagination and Workspace links passed at every size.

| Catalog size | App | Input p50 / p95 (ms) | First search p50 / p95 (ms) | Repeat search p50 / p95 (ms) |
| ---: | --- | ---: | ---: | ---: |
| 10,000 | Portal | 275 / 538 | 78 / 122 | 56 / 66 |
| 10,000 | Dictionary | 285 / 392 | 102 / 113 | 118 / 122 |
| 50,000 | Portal | 263 / 389 | 68 / 182 | 60 / 65 |
| 50,000 | Dictionary | 274 / 384 | 121 / 164 | 115 / 140 |

The Workspace response stayed at 379 bytes across all three sizes.
At 50,000 tables the full Finance catalog response was 5,799,846 bytes.
These runs used Finance only. Admin, timed pagination, and memory measurements
are open in the scale benchmark backlog.

## Launch trace and prewarming

The launch trace uses the deployed Streamlit 1.68.0 frontend, an already
seeded 2,400-table catalog, local TLS services, and the Finance demo session.
The HTTP document response took 1–2 ms locally. Before the changes, a first
visit still imported page dependencies and initialized public appearance
assets after the browser opened its WebSocket. The Streamlit health endpoint
was already healthy at that point.

The startup wrapper now prepares these dependencies before opening the UI
port. Dictionary imports non-search pages only when they are visited.
Both demo Nginx proxies compress public static text assets, with gzip
explicitly scoped away from session, authentication, and data endpoints.

One matched local trace per revision used Nginx 1.28.0 and Chromium's emulated
50 Mbit/s connection with 25 ms added latency. Values are elapsed from browser
navigation in milliseconds.

| Initial search stage | Portal before | Portal after | Dictionary before | Dictionary after |
| --- | ---: | ---: | ---: | ---: |
| WebSocket started | 559 | 451 | 556 | 459 |
| Search input message received | 737 | 608 | 781 | 635 |
| Search input visible | 913 | 759 | 894 | 740 |
| JavaScript transferred (bytes) | 2,757,194 | 803,766 | 2,902,252 | 828,465 |

In the same contexts, opening another tab transferred no additional
JavaScript. A subsequent three-sample unthrottled browser benchmark through
the updated proxy recorded input visibility of 360/274/271 ms for Portal
and 354/286/283 ms for Dictionary, and passed the fragment and Workspace
checks. The network comparison is a diagnostic experiment with one
first-visit observation per revision. Real Entra login, deployed ingress
latency and multi-replica cold starts remain unmeasured.

The startup script prepares shared dependencies only. Each session still
validates the user's identity and current authorized catalog. The Portal
Overview also fetches the full authorized catalog for its count and shelf,
which remains additional work on its landing route at larger catalog sizes.

### Python readiness and Redis bootstrap follow-up

The UI launchers now preload all page modules (Dictionary includes the
non-search pages), initialize role-neutral assets and verify the required
storage before listening. Each API compiles its OpenAPI document before
serving. The shared public JSON bootstrap cache is wired into Portal branding
and uses the durable revision to invalidate results across replicas.

A local four-service rehearsal using the synthetic snapshots and authenticated
TLS Redis completed all worker initialization, all four API readiness probes
and all three UI readiness probes. First OpenAPI requests took 3–4 ms locally.
Admin Console sign-in rendered in Chromium. The final isolated, unthrottled
three-sample paired search run through Nginx recorded the following p95 values.

| Metric | Portal (ms) | Dictionary (ms) |
| --- | ---: | ---: |
| Search input | 361 | 360 |
| First search | 135 | 100 |
| Repeat search | 86 | 99 |

All three local timings meet the current targets. An earlier run with test
suites active recorded a 538 ms Portal input, so the isolated result should
not be treated as a production guarantee. The shared cache is restricted
to public bootstrap data. Browser transfer, per-client authentication, and
role-filtered landing content still require separate measurement.
