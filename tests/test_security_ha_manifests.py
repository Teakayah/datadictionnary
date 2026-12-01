"""Tests for HA Helm schema guards, Redis auth/TLS templates, and K8s manifests."""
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


def test_schema_rejects_multi_replica_app_with_duckdb():
    schema = _load_schema()
    values = _load_values()
    values["app"]["replicas"] = 2
    values["config"]["userDataBackend"] = "duckdb"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=values, schema=schema)


def test_schema_rejects_replica_count_gt_1_with_duckdb():
    schema = _load_schema()
    values = _load_values()
    values["replicaCount"] = 2
    values["config"]["userDataBackend"] = "duckdb"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=values, schema=schema)


def test_schema_allows_multi_replica_with_postgres_backend():
    schema = _load_schema()
    values = copy.deepcopy(_load_values())
    values["app"]["replicas"] = 2
    values["replicaCount"] = 2
    values["config"]["userDataBackend"] = "postgres"
    jsonschema.validate(instance=values, schema=schema)


def test_helm_redis_template_configures_requirepass_and_tls():
    tpl = (CHART_DIR / "templates" / "deployment-redis.yaml").read_text(encoding="utf-8")
    assert "--requirepass" in tpl
    assert "REDIS_PASSWORD" in tpl
    assert "--tls-port" in tpl
    assert "--tls-cert-file" in tpl
    assert "--tls-key-file" in tpl
    assert "--tls-ca-cert-file" in tpl


def test_k8s_redis_and_secret_include_auth_and_postgres_placeholders():
    redis_dep = yaml.safe_load((K8S_DIR / "deployment-redis.yaml").read_text(encoding="utf-8"))
    container = redis_dep["spec"]["template"]["spec"]["containers"][0]
    assert "--requirepass" in container["args"]
    assert "$(REDIS_PASSWORD)" in container["args"]
    assert any(e["name"] == "REDIS_PASSWORD" for e in container["env"])

    secret = yaml.safe_load((K8S_DIR / "secret.yaml").read_text(encoding="utf-8"))
    assert "REDIS_PASSWORD" in secret["data"]
    assert "POSTGRES_DSN" in secret["data"]
