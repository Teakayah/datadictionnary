"""Check app integration and durable state in the synthetic four-app showcase."""

import argparse
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

VIEWER = "mock-ops-viewer"
APPROVER = "mock-access-approver"
FINANCE = "mock-human-finance"
EXPORT = {
    "catalog": "prod_catalog", "schema": "finance", "table": "gl_transactions",
    "format": "jsonl", "columns": ["department", "customer_email"],
}


def fetch(url, token, *, body=None, headers=None, status=200, jsonl=False):
    request = Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urlopen(request, timeout=20) as response:
            if response.status != status:
                raise RuntimeError(f"Unexpected response from {url}: {response.status}.")
            return [json.loads(line) for line in response] if jsonl else json.load(response)
    except HTTPError as error:
        if error.code != status:
            raise
        return None


def dataset_name(marker):
    return "phase6_" + marker.removeprefix("phase6-")


def record(console, table_api, marker):
    overview = fetch(f"{console}/api/v1/console/overview?env=development", VIEWER)
    reachable = {
        service["service"] for service in overview["services"]
        if service["status"] in {"healthy", "degraded"} and not service["stale"]
    }
    if reachable != {"portal", "dictionary_api", "table_data_api"}:
        raise RuntimeError("Admin Console did not reach all three downstream services.")

    url = f"{console}/api/v1/console/table-api/datasets?env=development"
    body = {
        "catalog": "prod_catalog", "schema": "ops", "table": dataset_name(marker),
        "classification": "internal", "allowed_columns": ["id"],
        "max_page_size": 100, "export_enabled": False, "status": "approved",
    }
    headers = {"X-Correlation-ID": marker, "Idempotency-Key": marker}
    fetch(url, VIEWER, body=body, headers=headers, status=403)
    result = fetch(url, APPROVER, body=body, headers=headers)
    if result["outcome"] != "success" or result["idempotent_replay"]:
        raise RuntimeError("Expected a new dataset policy through Admin Console.")
    if not fetch(url, APPROVER, body=body, headers=headers)["idempotent_replay"]:
        raise RuntimeError("Admin Console did not recognize the policy request replay.")

    export_path = f"{table_api}/api/v1/exports"
    job = fetch(export_path, FINANCE, body=EXPORT, status=202)
    return job["job_id"]


def verify(console, table_api, marker, job_id):
    filters = urlencode({"env": "development", "correlation_id": marker})
    audit = fetch(f"{console}/api/v1/console/audit?{filters}", VIEWER)
    services = sorted(event["service"] for event in audit["events"])
    if services != ["admin-console", "table-data-api"]:
        raise RuntimeError(f"Expected one correlated audit event from each companion, got {services!r}.")

    export_path = f"{table_api}/api/v1/exports/{job_id}"
    deadline = time.monotonic() + 90
    while True:
        job = fetch(export_path, FINANCE)
        if job["status"] == "completed":
            break
        if job["status"] not in {"queued", "running"} or time.monotonic() >= deadline:
            raise RuntimeError(f"Expected the export to complete, got {job['status']}.")
        time.sleep(2)
    rows = fetch(f"{export_path}/download", FINANCE, jsonl=True)
    if not rows or len(rows) != job["row_count"] or any(
        row["department"] != "finance" or "***@" not in row["customer_email"] for row in rows
    ):
        raise RuntimeError("The exported rows did not preserve the finance filter and email masking.")


def verify_snapshot(app, marker):
    import duckdb

    if app == "admin-console":
        path = os.environ["SNAPSHOT_DB_PATH"]
        queries = [("SELECT count(*) FROM console_audit_log WHERE correlation_id = ?", marker)]
    else:
        path = os.environ["DUCKDB_SNAPSHOT_PATH"]
        queries = [
            ("SELECT count(*) FROM audit_events WHERE correlation_id = ?", marker),
            ("SELECT count(*) FROM dataset_policies WHERE dataset_id = ?", f"prod_catalog.ops.{dataset_name(marker)}"),
        ]
    deadline = time.monotonic() + 90
    while True:
        try:
            with duckdb.connect(path, read_only=True) as conn:
                counts = [conn.execute(sql, [param]).fetchone()[0] for sql, param in queries]
        except (duckdb.BinderException, duckdb.CatalogException, duckdb.IOException):
            counts = []
        if counts and all(count == 1 for count in counts):
            return
        if any(count > 1 for count in counts) or time.monotonic() >= deadline:
            raise RuntimeError(f"Expected one record per {app} snapshot query, got {counts!r}.")
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=["record", "verify", "snapshot"])
    parser.add_argument("--marker", required=True)
    parser.add_argument("--console", default="http://admin-console-api:8010")
    parser.add_argument("--table-api", default="http://table-data-api-api:8000")
    parser.add_argument("--job-id")
    parser.add_argument("--app", choices=["admin-console", "table-data-api"])
    args = parser.parse_args()
    if not re.fullmatch(r"phase6-[a-f0-9]{32}", args.marker):
        parser.error("--marker requires phase6- followed by a UUID in hex.")
    if args.check == "record":
        print(record(args.console, args.table_api, args.marker))
    elif args.check == "verify":
        if not args.job_id or not re.fullmatch(r"exp-[a-f0-9]{14}", args.job_id):
            parser.error("--job-id requires the export ID returned by record.")
        verify(args.console, args.table_api, args.marker, args.job_id)
        print("Correlated audit records and the masked export passed.")
    else:
        if not args.app:
            parser.error("--app is required for the snapshot check.")
        verify_snapshot(args.app, args.marker)
        print(f"{args.app} snapshot passed.")


if __name__ == "__main__":
    main()
