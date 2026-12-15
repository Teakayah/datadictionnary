"""Check a running synthetic full-platform Compose stack from the Dictionary directory."""

import json
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

COMPOSE = ["docker", "compose", "-f", "compose.full-platform.yml"]
SERVICES = {
    "dd-api": ["dd-portal"],
    "dd-app": ["dd-portal"],
    "dd-portal": ["dd-api"],
    "dd-portal-ui": ["dd-portal", "dd-api", "table-data-api"],
    "admin-console-ui": ["admin-console"],
    "admin-console": ["dd-portal", "dd-api", "table-data-api"],
    "dd-sync-worker": [],
    "dd-portal-sync": [],
    "admin-console-sync": [],
    "table-data-api": [],
    "table-data-worker": [],
    "table-data-sync": [],
}
PORTS = {"dd-portal": 8000, "dd-api": 8080, "admin-console": 8010, "table-data-api": 8000}
PUBLIC = {
    "Portal API proxy": "8000/health/ready",
    "Portal UI proxy": "8000/_stcore/health",
    "Dictionary API proxy": "8501/health/ready",
    "Dictionary UI proxy": "8501/_stcore/health",
    "Admin UI": "8010/_stcore/health",
    "Admin API": "8011/health/ready",
    "Table API": "8090/health/ready",
    "Swagger": "8090/docs",
}

# Each check runs inside its source container. Keep credentials inside the process.
PROBE = """
import json, os, sys, time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from platform_core.redis_client import get_redis_client

if os.environ.get('ENVIRONMENT') != 'development':
    sys.exit(2)
failed = False
for name, url in json.loads(sys.argv[1]).items():
    start = time.perf_counter()
    try:
        if name == 'Redis':
            ok = get_redis_client(os.environ['REDIS_URL'], allow_in_memory_fallback=False).ping()
        else:
            with urlopen(url, timeout=5) as response:
                ok = response.status == 200 and response.url == url
        print(name, 'PASS' if ok else 'FAIL', round(1000*(time.perf_counter()-start), 1), 'ms')
        failed |= not ok
    except Exception as exc:
        print(name, 'FAIL', type(exc).__name__)
        failed = True
if sys.argv[2] == "dd-portal-ui":
    base = os.environ["TABLE_DATA_API_URL"]
    if base != "http://table-data-api:8000":
        sys.exit("Unexpected demo Table API address")
    for persona, expected in [("mock-finance", 200), ("mock-human-denied", 403)]:
        request = Request(base + "/api/v1/tables/prod_catalog/finance/gl_transactions/query",
                          data=json.dumps({"columns": ["amount"], "page_size": 1}).encode(),
                          headers={"Authorization": "Bearer " + persona, "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5) as response:
                status = response.status
        except HTTPError as exc:
            status = exc.code
        print("Table query", persona, status)
        failed |= status != expected
sys.exit(int(failed))
"""


def main():
    if not Path("compose.full-platform.yml").is_file():
        sys.exit("Run from the Data Dictionary checkout containing compose.full-platform.yml.")
    config = subprocess.run(
        [*COMPOSE, "config", "--format", "json"], capture_output=True, check=True, timeout=30
    )
    services = json.loads(config.stdout)["services"]
    for name in SERVICES:
        env = services[name]["environment"]
        if env.get("ENVIRONMENT") != "development" or not env.get("REDIS_URL", "").startswith("redis://"):
            sys.exit(f"{name} differs from the expected HTTP demo profile. Check its configuration.")
    print("Demo connectivity only. The profile uses HTTP and plaintext Redis.")
    failures = []
    for label, endpoint in PUBLIC.items():
        url = "http://127.0.0.1:" + endpoint
        try:
            with urlopen(url, timeout=5) as response:
                ok = response.status == 200 and response.url == url
        except OSError:
            ok = False
        print(label, "PASS" if ok else "FAIL")
        if not ok:
            failures.append(label)
    for source, targets in SERVICES.items():
        print(source, flush=True)
        checks = {"Redis": None}
        for target in targets:
            checks[target] = f"http://{target}:{PORTS[target]}/health/ready"
        try:
            result = subprocess.run(
                [*COMPOSE, "exec", "-T", source, "python", "-", json.dumps(checks), source],
                input=PROBE.encode(), timeout=40, check=False,
            )
            if result.returncode:
                failures.append(source)
        except subprocess.TimeoutExpired:
            failures.append(source)
    if failures:
        sys.exit("Failed checks for " + ", ".join(failures))
    subprocess.run(
        [*COMPOSE, "exec", "-T", "dd-api", "python", "scripts/check_joint_demo.py",
         "--portal", "http://dd-portal:8000", "--dictionary-api", "http://dd-api:8080"],
        check=True, timeout=180,
    )


if __name__ == "__main__":
    main()
