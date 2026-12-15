"""Validation tests for the platform-app wrapper chart, dependencies, compose stack, and workflows."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "charts" / "data-dictionary"
COMMON_CHART_DIR = REPO_ROOT.parent / "data-platform-common" / "charts" / "platform-app"


def _deep_merge(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _package_names(req_path: Path) -> set[str]:
    names: set[str] = set()
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        pkg = re.split(r"[<>=\[!;\s@]", line, maxsplit=1)[0].strip().lower()
        if pkg:
            names.add(pkg)
    return names


def test_chart_wrapper_references_platform_app_and_uses_thin_templates():
    chart = yaml.safe_load((CHART_DIR / "Chart.yaml").read_text(encoding="utf-8"))
    deps = chart.get("dependencies", [])
    assert len(deps) == 1
    assert deps[0]["name"] == "platform-app"
    assert "data-platform-common/charts/platform-app" in deps[0]["repository"]

    templates_dir = CHART_DIR / "templates"
    app_tpl = (templates_dir / "app.yaml").read_text(encoding="utf-8")
    api_tpl = (templates_dir / "api.yaml").read_text(encoding="utf-8")
    worker_tpl = (templates_dir / "sync-worker.yaml").read_text(encoding="utf-8")

    assert 'include "platform-app.deployment"' in app_tpl
    assert 'include "platform-app.service"' in app_tpl
    assert 'include "platform-app.ingress"' in app_tpl
    assert 'include "platform-app.deployment"' in api_tpl
    assert 'include "platform-app.hpa"' in api_tpl
    assert 'include "platform-app.deployment"' in worker_tpl
    assert "src.sync.daemon" in worker_tpl

    for name in ("serviceaccount.yaml", "configmap.yaml", "pvc.yaml", "networkpolicy.yaml"):
        text = (templates_dir / name).read_text(encoding="utf-8")
        assert "platform-app." in text


def test_no_raw_k8s_directory():
    assert not (REPO_ROOT / "k8s").exists()


def test_values_and_schema_enforce_platform_invariants_without_postgresql():
    schema_text = (CHART_DIR / "values.schema.json").read_text(encoding="utf-8")
    assert "postgres" not in schema_text.lower()

    values_text = (CHART_DIR / "values.yaml").read_text(encoding="utf-8")
    assert "postgres" not in values_text.lower()

    schema = json.loads(schema_text)
    base = yaml.safe_load(values_text)

    assert base["syncWorker"]["replicas"] == 1
    assert base["ingress"]["stickySession"]["enabled"] is True
    assert base["persistence"]["enabled"] is True
    assert base["redis"]["tls"]["enabled"] is True
    assert base["redis"]["auth"]["enabled"] is True
    assert base["redis"]["persistence"]["appendonly"] is True

    for preset in ("values.yaml", "values-prod.yaml", "values-showcase.yaml"):
        vals = base if preset == "values.yaml" else _deep_merge(base, yaml.safe_load((CHART_DIR / preset).read_text(encoding="utf-8")))
        jsonschema.validate(instance=vals, schema=schema)
        if COMMON_CHART_DIR.is_dir():
            common_schema = json.loads((COMMON_CHART_DIR / "values.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=vals, schema=common_schema)

    # syncWorker replicas != 1 must fail
    bad_worker = copy.deepcopy(base)
    bad_worker["syncWorker"]["replicas"] = 2
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_worker, schema=schema)

    # Redis TLS disabled in production must fail
    bad_tls = copy.deepcopy(base)
    bad_tls["environment"] = "production"
    bad_tls["redis"]["tls"]["enabled"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_tls, schema=schema)

    # Redis auth disabled must fail
    bad_auth = copy.deepcopy(base)
    bad_auth["redis"]["auth"]["enabled"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_auth, schema=schema)

    # Mock auth enabled in production must fail
    bad_mock = copy.deepcopy(base)
    bad_mock["environment"] = "production"
    bad_mock["auth"]["enableMockAuth"] = True
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_mock, schema=schema)

    # All-zero placeholder tenantId/clientId in production must fail
    bad_placeholder = copy.deepcopy(base)
    bad_placeholder["environment"] = "production"
    bad_placeholder["auth"]["tenantId"] = "00000000-0000-0000-0000-000000000000"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_placeholder, schema=schema)

    # Per-component NetworkPolicy and CIDR allowlist in api-ingress
    np_tpl = (CHART_DIR / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert '"component" "app"' in np_tpl
    assert '"component" "api"' in np_tpl
    assert '"component" "sync-worker"' in np_tpl
    assert '"denyIngress" true' in np_tpl
    assert "app.kubernetes.io/component: redis" in np_tpl
    assert '"component" "sync-job" "denyIngress" true' in np_tpl
    api_ing = (CHART_DIR / "templates" / "api-ingress.yaml").read_text(encoding="utf-8")
    assert "whitelist-source-range" in api_ing
    prod_vals = yaml.safe_load((CHART_DIR / "values-prod.yaml").read_text(encoding="utf-8"))
    assert prod_vals["ingress"]["privateCidrs"]


def test_optional_helm_lint_when_helm_installed(tmp_path):
    helm_bin = shutil.which("helm")
    if helm_bin is None:
        pytest.skip("helm CLI not installed in this environment")
    if not COMMON_CHART_DIR.is_dir():
        pytest.skip("The shared Helm chart is required.")
    chart = tmp_path / "app/charts/data-dictionary"
    shutil.copytree(CHART_DIR, chart, ignore=shutil.ignore_patterns("Chart.lock", "charts"))
    shutil.copytree(COMMON_CHART_DIR, tmp_path / "data-platform-common/charts/platform-app")
    subprocess.run([helm_bin, "dependency", "build", str(chart)], check=True)
    subprocess.run([helm_bin, "lint", "--strict", str(chart)], check=True)
    subprocess.run([helm_bin, "template", "dictionary", str(chart)], check=True, capture_output=True)


def test_showcase_handoff_respects_network_policy_settings(tmp_path):
    helm = shutil.which("helm")
    if not helm or not COMMON_CHART_DIR.is_dir() or not (REPO_ROOT.parent / "dataportal").is_dir():
        pytest.skip("helm and sibling Portal and shared-platform checkouts are required.")
    subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/package_joint_chart.py"),
         "--helm", helm, "--destination", str(tmp_path)],
        check=True, capture_output=True,
    )
    command = [
        helm, "template", "joint", str(tmp_path / "joint-deployment-0.1.0.tgz"),
        "-f", str(REPO_ROOT / "charts/joint-deployment/values-showcase.yaml"),
    ]
    default = yaml.safe_load_all(subprocess.check_output(command, text=True))
    assert not any(item and item["kind"] == "NetworkPolicy" for item in default)

    enabled = subprocess.check_output(
        command + ["--set", "data-dictionary.networkPolicy.enabled=true",
                   "--set", "data-portal.platform-app.networkPolicy.enabled=true"],
        text=True,
    )
    resources = {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(enabled) if obj}
    expected = resources["Deployment", "dd-portal-api"]["spec"]["selector"]["matchLabels"]
    ingress = resources["NetworkPolicy", "joint-allow-demo-handoff"]["spec"]
    egress = resources["NetworkPolicy", "joint-demo-handoff"]["spec"]
    assert ingress["podSelector"]["matchLabels"] == expected
    assert egress["egress"][0]["to"][0]["podSelector"]["matchLabels"] == expected


def test_requirements_and_extras_match_common_platform_standard():
    runtime_pkgs = _package_names(REPO_ROOT / "requirements.txt")
    for dropped in ("requests", "python-jose", "python-dotenv", "streamlit-js-eval", "streamlit-autorefresh"):
        assert dropped not in runtime_pkgs, f"Dropped package still in requirements.txt: {dropped}"

    for required in ("pyjwt", "platform-core", "platform-ui", "httpx", "redis", "msal"):
        assert required in runtime_pkgs, f"Missing required package in requirements.txt: {required}"

    req_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "PyJWT[crypto]" in req_text

    dev_pkgs = _package_names(REPO_ROOT / "requirements-dev.txt")
    extras_pkgs = _package_names(REPO_ROOT / "requirements-extras.txt")
    for extra in ("locust", "faker", "python-pptx"):
        assert extra in extras_pkgs, f"Missing {extra} in requirements-extras.txt"
        assert extra not in dev_pkgs, f"{extra} should be moved out of requirements-dev.txt"


def test_workflows_reference_common_reusable_workflows():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    cd = (REPO_ROOT / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
    assert "data-platform-common/.github/workflows/reusable-python-ci.yml" in ci
    assert "data-platform-common/.github/workflows/reusable-helm-cd.yml" in cd


def test_compose_full_platform_is_pure_python_with_redis_aof_and_sync_worker():
    compose_path = REPO_ROOT / "compose.full-platform.yml"
    compose_text = compose_path.read_text(encoding="utf-8")
    assert "postgres" not in compose_text.lower()
    assert "node:" not in compose_text.lower()

    compose = yaml.safe_load(compose_text)
    services = compose["services"]
    assert "dd-redis" in services
    redis_cmd = " ".join(str(part) for part in services["dd-redis"]["command"])
    assert "--appendonly" in redis_cmd
    assert "yes" in redis_cmd
    assert "--requirepass" in redis_cmd

    assert "dd-sync-worker" in services
    worker_cmd = " ".join(str(part) for part in services["dd-sync-worker"]["command"])
    assert "src.sync.daemon" in worker_cmd


def test_compose_table_data_sync_waits_for_snapshot_volume_ownership():
    compose_path = REPO_ROOT / "compose.full-platform.yml"
    services = yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"]
    sync = services["table-data-sync"]
    initializer = services["table-data-snapshot-init"]

    assert sync["depends_on"]["table-data-snapshot-init"]["condition"] == "service_completed_successfully"
    assert sync["volumes"] == initializer["volumes"]
    assert initializer["network_mode"] == "none"
    assert initializer["cap_add"] == ["CHOWN"]
    for reader in ("table-data-api", "table-data-worker"):
        assert f"{sync['volumes'][0]}:ro" in services[reader]["volumes"]
