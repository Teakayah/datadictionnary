"""Record and verify disposable showcase canaries through each API and its snapshot."""

import argparse
import os
import re
import time
from urllib.parse import urlencode

RECOVERY_TABLE = "research_org.finance.encumbrances_history"
PORTAL_TOKEN = "mock-finance"
DICTIONARY_READER_TOKEN = "mock-ops-viewer"
AUDIT_ACTION = "groups_cache.flush"


def audit_url(dictionary, marker):
    query = urlencode({"correlation_id": marker, "action": AUDIT_ACTION})
    return f"{dictionary}/api/v1/admin/audit?{query}"


def record_audit(dictionary, marker):
    from check_joint_demo import fetch

    url = audit_url(dictionary, marker)
    if fetch(url, DICTIONARY_READER_TOKEN):
        raise ValueError("The recovery audit event already exists.")
    result = fetch(
        f"{dictionary}/api/v1/admin/groups-cache/flush",
        "mock-service-operator",
        body={"user_oid": "phase6-showcase-canary"},
        extra_headers={
            "X-Target-Environment": "development",
            "X-Correlation-ID": marker,
            "Idempotency-Key": marker,
        },
    )
    if result["correlation_id"] != marker or result["status"] != "flushed":
        raise ValueError("The Dictionary API did not record the recovery audit event.")


def verify_api(app, url, marker):
    from check_joint_demo import fetch

    if app == "dictionary":
        events = fetch(audit_url(url, marker), DICTIONARY_READER_TOKEN)
        if len(events) != 1 or events[0]["correlation_id"] != marker or events[0]["action"] != AUDIT_ACTION:
            raise ValueError("Expected exactly one recovery audit event.")
    else:
        bootstrap = fetch(f"{url}/api/v1/portal/bootstrap", PORTAL_TOKEN)
        if not any(
            item["asset_type"] == "table" and item["asset_id"] == RECOVERY_TABLE
            for item in bootstrap["pinned_items"]
        ):
            raise ValueError("Expected the recovery pin in the Portal response.")


def verify_snapshot(app, marker, *, absent=False, timeout=90):
    import duckdb

    if app == "dictionary":
        path = os.environ["DUCKDB_USER_DATA_PATH"]
        query = "SELECT count(*) FROM admin_audit_events WHERE correlation_id = ? AND action = ?"
        params = [marker, AUDIT_ACTION]
    else:
        path = os.environ["PORTAL_SNAPSHOT_PATH"]
        query = "SELECT count(*) FROM portal_preferences WHERE user_oid = ? AND asset_id = ? AND pref_type = ?"
        params = ["mock-oid-finance", RECOVERY_TABLE, "pin"]
    deadline = time.monotonic() + timeout
    expected = 0 if absent else 1
    while True:
        try:
            with duckdb.connect(path, read_only=True) as connection:
                count, = connection.execute(query, params).fetchone()
        except duckdb.BinderException:
            # A new snapshot can still have an empty table without these columns.
            count = 0
        if count == expected:
            return
        if absent or count > 1 or time.monotonic() >= deadline:
            raise ValueError(f"{app} snapshot returned {count} recovery records, expected {expected}.")
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=["record-audit", "api", "snapshot"])
    parser.add_argument("app", choices=["portal", "dictionary"])
    parser.add_argument("--marker", required=True)
    parser.add_argument("--url")
    parser.add_argument("--absent", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"phase6-[a-f0-9]{32}", args.marker):
        parser.error("--marker must be phase6- followed by a UUID in hex.")
    if args.check in {"record-audit", "api"} and not args.url:
        parser.error("--url is required for API checks.")
    if args.check == "record-audit" and args.app != "dictionary":
        parser.error("The recovery audit is recorded through Dictionary.")
    if args.check == "record-audit":
        record_audit(args.url, args.marker)
    elif args.check == "api":
        verify_api(args.app, args.url, args.marker)
    else:
        verify_snapshot(args.app, args.marker, absent=args.absent)
    print(f"{args.app} {args.check} passed.")


if __name__ == "__main__":
    main()
