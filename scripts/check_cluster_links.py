"""Run read-only TLS checks in each ready application replica in a staging namespace."""

import argparse
import json
import subprocess
import sys

PROBE = """
import os, socket, ssl, sys, time
from urllib.request import build_opener, HTTPSHandler, ProxyHandler
from platform_core.redis_client import get_redis_client

role, service, port = sys.argv[1:]
if os.environ.get("ENVIRONMENT") not in ("production", "staging"):
    sys.exit("Requires a staging or production profile")
context = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
def check():
    if port:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as sock:
            with context.wrap_socket(sock, server_hostname=service) as listener:
                print("listener", listener.version())
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as sock:
            with context.wrap_socket(sock, server_hostname=service.rsplit("-", 1)[0] + "-backend"):
                print("ingress identity verified")
    if not os.environ["REDIS_URL"].startswith("rediss://") or not get_redis_client().ping():
        sys.exit("Redis TLS check failed")
    print("Redis TLS ping passed")
    keys = []
    if role in ("ui", "app"):
        keys.extend(["PORTAL_API_URL", "ADMIN_CONSOLE_API_URL"])
    if role in ("api", "ui", "app"):
        keys.extend(["DD_API_URL", "TABLE_DATA_API_URL"])
    for key in keys:
        base = os.getenv(key)
        if not base:
            continue
        if not base.startswith("https://"):
            sys.exit(key + " needs HTTPS")
        url = base.rstrip("/") + "/health/ready"
        start = time.monotonic()
        with opener.open(url, timeout=5) as response:
            if response.status != 200 or response.url != url:
                sys.exit(key + " readiness failed")
        print(key, round((time.monotonic() - start) * 1000, 1), "ms")
try:
    check()
except Exception as error:
    sys.exit(type(error).__name__ + " during transport verification")
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--release", action="append", required=True)
    args = parser.parse_args()
    kubectl = ["kubectl", "--context", args.context, "--namespace", args.namespace]
    failures = []
    for release in args.release:
        selector = f"app.kubernetes.io/instance={release},app.kubernetes.io/part-of=data-platform"
        output = subprocess.check_output([*kubectl, "get", "pods", "-l", selector, "-o", "json"], timeout=30)
        count = 0
        for pod in json.loads(output)["items"]:
            meta = pod["metadata"]
            role = meta["labels"].get("app.kubernetes.io/component")
            if role not in ("api", "ui", "app", "sync-worker", "worker") or meta.get("deletionTimestamp"):
                continue
            name = meta["name"]
            count += 1
            print(name, flush=True)
            conditions = pod["status"].get("conditions", [])
            if not any(c["type"] == "Ready" and c["status"] == "True" for c in conditions):
                failures.append(name + " unready")
                continue
            container = next(c for c in pod["spec"]["containers"] if c["name"] == role)
            port = ""
            if role in ("api", "ui", "app"):
                port = str(next(p["containerPort"] for p in container["ports"] if p["name"] == "https"))
            service = name.rsplit("-", 2)[0]
            try:
                subprocess.run(
                    [*kubectl, "exec", "-i", name, "-c", role, "--", "python", "-", role, service, port],
                    input=PROBE.encode(), check=True, timeout=45,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                failures.append(name)
        if not count:
            failures.append(release + " had no application pods")
    if failures:
        sys.exit("Failures: " + ", ".join(failures))


if __name__ == "__main__":
    main()
