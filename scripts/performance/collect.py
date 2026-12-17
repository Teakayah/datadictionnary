"""Aggregate redacted performance events from app containers on standard input."""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

EVENT = "platform.performance.v1"
OPERATIONS = {
    "portal.search", "portal.workspace_access", "dictionary.workspace_access",
    "dictionary.search", "dictionary.suggest", "dictionary.rank",
}


def summarize(lines):
    operations = defaultdict(list)
    for line in lines:
        # Container and Kubernetes logs can prepend service or pod names.
        _, sep, payload = line.partition('{"event":"platform.performance.v1",')
        if not sep:
            continue
        try:
            event = json.loads(sep + payload)
            name = event["operation"]
            duration = event["duration_ms"]
            items = event["items"]
            size = event["response_bytes"]
            failed = event["failed"]
            if (
                not isinstance(name, str) or name not in OPERATIONS
                or type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0
                or type(items) is not int or items < 0
                or type(size) is not int or size < 0
                or type(failed) is not bool
            ):
                continue
        except (ValueError, KeyError, OverflowError):
            continue
        operations[name].append((duration, items, size, failed))

    report = {}
    for name, samples in operations.items():
        durations = sorted(duration for duration, _, _, _ in samples)
        report[name] = {
            "count": len(samples),
            "failed": sum(failed for _, _, _, failed in samples),
            "p50_ms": median(durations),
            "p95_ms": durations[math.ceil(0.95 * len(durations)) - 1],
            "max_items": max(items for _, items, _, _ in samples),
            "max_response_bytes": max(size for _, _, size, _ in samples),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--require", choices=sorted(OPERATIONS), action="append", default=[])
    args = parser.parse_args()
    report = summarize(sys.stdin)
    serialized = json.dumps({"event_schema": EVENT, "operations": report}, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    missing = {name for name in args.require if report.get(name, {}).get("count", 0) == 0}
    if missing:
        raise SystemExit(f"Missing required performance events: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    main()
