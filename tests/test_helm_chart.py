from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "charts" / "data-dictionary"


def _deep_merge(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _load_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _load_schema() -> dict:
    return json.loads((CHART_DIR / "values.schema.json").read_text(encoding="utf-8"))


def test_chart_metadata():
    chart = _load_yaml(CHART_DIR / "Chart.yaml")
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "data-dictionary"
    assert chart["type"] == "application"
    assert chart["version"]
    deps = chart.get("dependencies", [])
    assert any(d.get("name") == "platform-app" for d in deps)


@pytest.mark.parametrize(
    "preset",
    ["values.yaml", "values-showcase.yaml", "values-prod.yaml"],
)
def test_values_profiles_validate_against_schema(preset: str):
    schema = _load_schema()
    base = _load_yaml(CHART_DIR / "values.yaml")
    values = base if preset == "values.yaml" else _deep_merge(base, _load_yaml(CHART_DIR / preset))
    jsonschema.validate(instance=values, schema=schema)


def test_schema_rejects_mock_auth_in_production():
    schema = _load_schema()
    values = _load_yaml(CHART_DIR / "values.yaml")
    values["environment"] = "production"
    values["auth"]["enableMockAuth"] = True

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=values, schema=schema)


def test_prod_preset_disables_mock_auth_and_uses_external_secrets():
    base = _load_yaml(CHART_DIR / "values.yaml")
    prod = _deep_merge(base, _load_yaml(CHART_DIR / "values-prod.yaml"))
    assert prod["environment"] == "production"
    assert prod["auth"]["enableMockAuth"] is False
    assert prod["config"]["DEMO_DATA"] == "false"
    assert prod["redis"]["tls"]["enabled"] is True
    assert prod["redis"]["auth"]["enabled"] is True
    assert prod["redis"]["auth"]["existingSecret"]
    assert prod["secrets"]
    assert "envFrom" not in prod


def test_showcase_preset_is_offline_self_contained():
    base = _load_yaml(CHART_DIR / "values.yaml")
    showcase = _deep_merge(base, _load_yaml(CHART_DIR / "values-showcase.yaml"))
    assert showcase["environment"] == "development"
    assert showcase["auth"]["enableMockAuth"] is True
    assert showcase["config"]["DEMO_DATA"] == "true"
    assert showcase["persistence"]["enabled"] is False
    assert showcase["syncWorker"]["enabled"] is False
    assert showcase["syncWorker"]["replicas"] == 1
    assert showcase["cronJob"]["enabled"] is False


def test_cronjob_template_runs_sync_metadata():
    cronjob_tpl = (CHART_DIR / "templates" / "cronjob.yaml").read_text(encoding="utf-8")
    assert "scripts/sync_metadata.py" in cronjob_tpl
    assert "nightly_sync.py" not in cronjob_tpl


def test_templates_have_balanced_helm_delimiters():
    tpl_dir = CHART_DIR / "templates"
    files = sorted(p for p in tpl_dir.iterdir() if p.is_file())
    assert files, "Expected Helm templates in charts/data-dictionary/templates/"

    block_open_re = re.compile(r"\{\{-?\s*(?:if|range|with|define)\b")
    block_end_re = re.compile(r"\{\{-?\s*end\b")

    for path in files:
        text = path.read_text(encoding="utf-8")
        no_comments = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", text, flags=re.DOTALL)
        assert no_comments.count("{{") == no_comments.count("}}"), f"Unbalanced braces in {path.name}"
        opens = len(block_open_re.findall(no_comments))
        ends = len(block_end_re.findall(no_comments))
        assert opens == ends, f"Unbalanced template blocks in {path.name}: {opens} opens vs {ends} ends"
        assert "envFrom:" not in text, f"envFrom is forbidden in {path.name}"


def test_ci_and_cd_pipelines_use_reusable_workflows_and_helm():
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    cd_path = REPO_ROOT / ".github" / "workflows" / "cd.yml"
    azdo_path = REPO_ROOT / "azure-pipelines.yml"

    assert not (REPO_ROOT / ".github" / "workflows" / "deploy.yml").exists()

    for pipeline_path in (ci_path, cd_path, azdo_path):
        loaded = yaml.safe_load(pipeline_path.read_text(encoding="utf-8"))
        assert isinstance(loaded, dict), f"Failed to parse {pipeline_path} as YAML mapping"

    ci_text = ci_path.read_text(encoding="utf-8")
    assert "data-platform-common/.github/workflows/reusable-python-ci.yml" in ci_text
    assert re.search(
        r"uses:\s*Teakayah/data-platform-common/\.github/workflows/reusable-python-ci\.yml@[0-9a-f]{40}\b",
        ci_text,
    )
    assert "k8s/" not in ci_text

    cd_text = cd_path.read_text(encoding="utf-8")
    assert "data-platform-common/.github/workflows/reusable-helm-cd.yml" in cd_text
    assert re.search(
        r"uses:\s*Teakayah/data-platform-common/\.github/workflows/reusable-helm-cd\.yml@[0-9a-f]{40}\b",
        cd_text,
    )
    assert "charts/data-dictionary" in cd_text
    assert "k8s/" not in cd_text

    azdo_text = azdo_path.read_text(encoding="utf-8")
    assert "HelmDeploy@0" in azdo_text
    assert "charts/data-dictionary" in azdo_text
    assert "k8s/secret.yaml" not in azdo_text
    assert "k8s/deployment.yaml" not in azdo_text
