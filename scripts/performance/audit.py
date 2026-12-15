"""Pair local Table API and platform-core checkouts on identical synthetic audit snapshots."""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DATASET = "prod_catalog.finance.gl_transactions"
SIZES = (1_000, 10_000, 100_000)


def run_samples(path):
    from platform_core.redis_client import InMemoryRedisClient
    from src.store import StateStore

    outcomes = {}
    for size, count in zip(SIZES, (30, 20, 8)):
        store = StateStore(redis_client=InMemoryRedisClient(), snapshot_path=path / f"{size}.duckdb",
                           seed_defaults=False)
        try:
            def lookup():
                return store.find_onboarding_events(DATASET, "actor-match", "correlation-match")

            def metrics():
                return store.get_metrics_snapshot()["audit_events_total"]

            for overlay in ("empty", "pending"):
                expected = [str(size // 2)]
                if overlay == "pending":
                    expected = ["0", "pending-0"]
                    for i in range(32):
                        store.outbox.write_upsert("audit_events", "event_id", {
                            "event_id": str(i), "action": "table.query", "table_full_name": DATASET,
                            "actor_oid": "actor-match" if i == 0 else "actor-other",
                            "correlation_id": "correlation-match", "outcome": "success",
                        })
                        store.outbox.write_upsert("audit_events", "event_id", {
                            "event_id": f"pending-{i}", "action": "table.query", "table_full_name": DATASET,
                            "actor_oid": "actor-match" if i == 0 else "actor-other",
                            "correlation_id": "correlation-match", "outcome": "success",
                        })
                        to_delete = size // 2 if i == 0 else size - i
                        store.outbox.write_delete("audit_events", "event_id", str(to_delete))
                assert [row["event_id"] for row in lookup()] == expected
                assert metrics() == size
                for label, operation in (("lookup", lookup), ("metrics", metrics)):
                    samples = []
                    for _ in range(count):
                        start = time.perf_counter_ns()
                        operation()
                        samples.append((time.perf_counter_ns() - start) / 1_000_000)
                    outcomes[f"{size}/{overlay}/{label}"] = statistics.median(samples)
        finally:
            store.close()
    print(json.dumps(outcomes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Directory containing both baseline repositories")
    parser.add_argument("--fixture", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled for the correctness checks")
    if args.fixture:
        run_samples(args.fixture)
        return
    if not args.baseline or args.baseline.resolve() == ROOT:
        parser.error("Supply a separate --baseline checkout directory")

    import duckdb

    records = {"baseline": [], "candidate": []}
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        for size in SIZES:
            conn = duckdb.connect(str(path / f"{size}.duckdb"))
            conn.execute("""
                CREATE TABLE audit_events AS SELECT
                    CAST(i AS VARCHAR) AS event_id, 'table.query' AS action,
                    'prod_catalog.finance.gl_transactions' AS table_full_name,
                    CASE WHEN i = ? THEN 'actor-match' ELSE 'actor-other' END AS actor_oid,
                    'correlation-match' AS correlation_id,
                    'success' AS outcome
                FROM range(?) AS fixture(i)
            """, [size // 2, size])
            conn.close()
        for ordered in (("baseline", "candidate"), ("candidate", "baseline"), ("baseline", "candidate")):
            for name in ordered:
                revision_path = args.baseline.resolve() if name == "baseline" else ROOT
                paths = [revision_path / "table-data-api"]
                paths.extend(revision_path / "data-platform-common" / "packages" / package / "src"
                             for package in ("platform-core", "platform-ui"))
                if not all(p.is_dir() for p in paths):
                    parser.error(f"Missing Table API or platform-core/UI under {revision_path}")
                env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths)), "PYTHONDONTWRITEBYTECODE": "1"}
                raw = subprocess.check_output([sys.executable, __file__, "--fixture", str(path)], env=env)
                records[name].append(json.loads(raw))
    summary = {
        key: {name: statistics.median(record[key] for record in results) for name, results in records.items()}
        for key in records["baseline"][0]
    }
    for result in summary.values():
        result["speedup"] = result["baseline"] / result["candidate"]
    print(json.dumps({"units": "ms", "round_medians": records, "summary": summary}, indent=2))


if __name__ == "__main__":
    main()
