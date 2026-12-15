"""Tests for platform-app HA Helm schema guards and Redis auth/TLS/AOF templates."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "charts" / "data-dictionary"
K8S_DIR = REPO_ROOT / "k8s"


def _load_schema() -> dict:
    return json.loads((CHART_DIR / "values.schema.json").read_text(encoding="utf-8"))


def _load_values() -> dict:
    return yaml.safe_load((CHART_DIR / "values.yaml").read_text(encoding="utf-8"))


def test_raw_k8s_directory_removed():
    assert not K8S_DIR.exists(), "Raw k8s/ manifests must be deleted in favor of charts/data-dictionary/"


def test_schema_enforces_sync_worker_single_replica():
    schema = _load_schema()
    values = copy.deepcopy(_load_values())
    values["syncWorker"]["replicas"] = 2
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=values, schema=schema)


def test_schema_enforces_redis_auth_aof_and_prod_tls():
    schema = _load_schema()

    no_auth = copy.deepcopy(_load_values())
    no_auth["redis"]["auth"]["enabled"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=no_auth, schema=schema)

    no_aof = copy.deepcopy(_load_values())
    no_aof["redis"]["persistence"]["appendonly"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=no_aof, schema=schema)

    no_tls_prod = copy.deepcopy(_load_values())
    no_tls_prod["environment"] = "production"
    no_tls_prod["redis"]["tls"]["enabled"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=no_tls_prod, schema=schema)


def test_schema_forbids_env_from_and_root_containers():
    schema = _load_schema()

    with_env_from = copy.deepcopy(_load_values())
    with_env_from["envFrom"] = [{"secretRef": {"name": "dd-secrets"}}]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=with_env_from, schema=schema)

    root_ctx = copy.deepcopy(_load_values())
    root_ctx["securityContext"]["runAsNonRoot"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=root_ctx, schema=schema)


def test_helm_redis_template_configures_requirepass_aof_and_tls():
    tpl = (CHART_DIR / "templates" / "redis.yaml").read_text(encoding="utf-8")
    assert "--appendonly" in tpl
    assert "/tmp/redis-auth.conf" in tpl
    assert "requirepass" in tpl
    assert "--requirepass" not in tpl
    assert "$(REDIS_PASSWORD)" not in tpl
    assert "REDIS_PASSWORD" in tpl
    assert "--tls-auth-clients" in tpl
    assert "--tls-port" in tpl
    assert "--tls-cert-file" in tpl
    assert "--tls-key-file" in tpl
    assert "--tls-ca-cert-file" in tpl


def test_helm_networkpolicy_covers_redis_and_sync_job():
    np_tpl = (CHART_DIR / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert "app.kubernetes.io/component: redis" in np_tpl
    assert '"component" "sync-job" "denyIngress" true' in np_tpl


def test_values_prod_restricts_ingress_private_cidrs():
    prod_vals = yaml.safe_load((CHART_DIR / "values-prod.yaml").read_text(encoding="utf-8"))
    cidrs = prod_vals.get("ingress", {}).get("privateCidrs") or []
    assert len(cidrs) >= 1
