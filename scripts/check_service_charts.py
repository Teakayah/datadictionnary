"""Render sibling checkouts with their actual shared library and verify production links."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
COMMON = WORKSPACE / "data-platform-common/charts/platform-app"
CHARTS = {
    "data-dictionary": ROOT,
    "data-portal": WORKSPACE / "dataportal",
    "admin-console": WORKSPACE / "admin-console",
    "table-data-api": WORKSPACE / "table-data-api",
}
COMPONENT = "app.kubernetes.io/component"
NGINX = "nginx.ingress.kubernetes.io/"


class StrictLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError(f"Duplicate YAML keys at {node.start_mark}")
        return result


def verify(documents):
    policies = {}
    pods = {}
    services = {}
    ingresses = []
    for doc in filter(None, documents):
        spec = doc.get("spec")
        kind = doc["kind"]
        if kind == "NetworkPolicy":
            component = spec["podSelector"]["matchLabels"][COMPONENT]
            assert component not in policies, component
            policies[component] = spec
        elif kind == "Deployment":
            pods[spec["template"]["metadata"]["labels"][COMPONENT]] = spec["template"]
        elif kind == "CronJob":
            pods["sync-job"] = spec["jobTemplate"]["spec"]["template"]
        elif kind == "Service":
            services[doc["metadata"]["name"]] = spec
        elif kind == "Ingress":
            ingresses.append(doc)
    assert pods and ingresses and "api" in pods
    for ingress in ingresses:
        annotations = ingress["metadata"]["annotations"]
        assert ingress["spec"]["tls"]
        assert annotations[NGINX + "backend-protocol"] == "HTTPS"
        assert annotations[NGINX + "proxy-ssl-verify"] == "on"
        assert annotations[NGINX + "proxy-ssl-server-name"] == "on"
        assert annotations[NGINX + "proxy-ssl-name"].endswith("-backend")
        assert annotations[NGINX + "proxy-ssl-secret"].endswith("/platform-upstream-ca")
    secrets = set()
    for role, pod in pods.items():
        policy = policies[role]
        selector = policy["podSelector"]["matchLabels"]
        assert selector.items() <= pod["metadata"]["labels"].items()
        assert "app.kubernetes.io/instance" in selector
        assert set(policy["policyTypes"]) == {"Ingress", "Egress"}
        for rule in policy["egress"]:
            assert rule["to"] and rule["ports"]
            assert all(peer.get("podSelector", {}).get("matchLabels") for peer in rule["to"])
        for rule in policy["ingress"]:
            assert rule["ports"] and rule["from"]
            for peer in rule["from"]:
                labels = peer["podSelector"]["matchLabels"]
                if "namespaceSelector" in peer:
                    assert labels[COMPONENT] == "controller"
                else:
                    assert labels == policies[labels[COMPONENT]]["podSelector"]["matchLabels"]
        container = pod["spec"]["containers"][0]
        volumes = {v["name"]: v for v in pod["spec"]["volumes"]}
        env = {e["name"]: e for e in container["env"]}
        assert env["SSL_CERT_FILE"]["value"] == "/etc/platform/trust/ca.crt"
        assert volumes["service-trust"]["configMap"]["name"] == "platform-service-ca"
        if role != "sync-job":
            secrets.add(env["REDIS_URL"]["valueFrom"]["secretKeyRef"]["name"])
        if role not in ("api", "app", "ui"):
            assert not policy["ingress"] and "service-tls" not in volumes
            continue
        for probe in ("livenessProbe", "readinessProbe"):
            assert container[probe]["httpGet"]["scheme"] == "HTTPS"
        assert volumes["service-tls"]["secret"]["secretName"].endswith(f"-{role}-tls")
        for file in ("tls.crt", "tls.key"):
            assert f"/etc/platform/tls/{file}" in " ".join(container["command"])
        if role == "api":
            continue
        for key in ("PORTAL_API_URL", "ADMIN_CONSOLE_API_URL"):
            if key not in env:
                continue
            name, service = next((n, s) for n, s in services.items() if s["selector"][COMPONENT] == "api")
            port = service["ports"][0]
            assert env[key]["value"] == f"https://{name}:{port['port']}"
            assert any(
                {"podSelector": {"matchLabels": service["selector"]}} in rule["to"]
                and {"protocol": "TCP", "port": port["targetPort"]} in rule["ports"]
                for rule in policy["egress"]
            )
            assert any({"podSelector": {"matchLabels": selector}} in rule["from"]
                       for rule in policies["api"]["ingress"])
    assert len(secrets) == 1
    print("Verified", sorted(pods), "with", len(ingresses), "ingress resources")
    return secrets.pop()


def verify_joint(directory):
    joint = directory / "joint-deployment"
    shutil.copytree(ROOT / "charts/joint-deployment", joint, ignore=shutil.ignore_patterns("charts"))
    for name in ("data-dictionary", "data-portal"):
        shutil.copytree(directory / name, joint / "charts" / name)
    command = ["helm", "template", "integration", str(joint), "-f", str(joint / "values-production.example.yaml")]
    for prefix in ("data-dictionary", "data-portal.platform-app"):
        command.extend(["--set-string", prefix + ".image.digest=sha256:" + "a" * 64])
    docs = list(filter(None, yaml.load_all(subprocess.check_output(command, text=True), Loader=StrictLoader)))
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}
    target = policies["dd-api"]
    for role in ("app", "api", "sync-worker"):
        source = policies["dd-portal-" + role]
        allowed = role != "sync-worker"
        assert any(
            {"podSelector": target["podSelector"]} in r["to"] and {"protocol": "TCP", "port": 8080} in r["ports"]
            for r in source["egress"]
        ) == allowed
        assert any(
            {"podSelector": source["podSelector"]} in r["from"] and {"protocol": "TCP", "port": 8080} in r["ports"]
            for r in target["ingress"]
        ) == allowed
    print("Joint production Portal to Dictionary rules verified")


def main():
    if not __debug__:
        raise RuntimeError("Run without Python optimization to enable assertions")
    credentials = set()
    with tempfile.TemporaryDirectory() as directory:
        for name, repo in CHARTS.items():
            print(name, flush=True)
            chart = Path(directory) / name
            shutil.copytree(repo / "charts" / name, chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
            shutil.copytree(COMMON, chart / "charts/platform-app")
            prefix = "platform-app." if name in ("data-portal", "table-data-api") else ""
            options = ["--set-string", prefix + "image.digest=sha256:" + "a" * 64]
            subprocess.run(["helm", "lint", "--strict", str(chart), *options], check=True)
            command = ["helm", "template", "audit", str(chart), *options]
            for extra in ([[], ["-f", str(chart / "values-prod.yaml")]] if name == "data-dictionary" else [[]]):
                rendered = subprocess.check_output(command + extra, text=True)
                credentials.add(verify(yaml.load_all(rendered, Loader=StrictLoader)))
            for setting, error in (
                ("networkPolicy.enabled=false", "NetworkPolicy is required"),
                ("config.TABLE_DATA_API_URL=http://example.invalid", "requires HTTPS"),
                ("ingress.tls.enabled=false", "TLS"),
                ("redis.tls.enabled=false", "TLS"),
                ("networkPolicy.egressPorts[0]=80", "legacy"),
            ):
                result = subprocess.run(command + ["--set", prefix + setting], capture_output=True, text=True)
                field = setting.split("=")[0]
                schema_error = "schema" in result.stderr and (
                    field in result.stderr or field.replace(".", "/") in result.stderr
                )
                assert result.returncode and (error in result.stderr or schema_error), (setting, result.stderr)
        verify_joint(Path(directory))
    assert len(credentials) == len(CHARTS), "Each service needs its own Redis credentials"


if __name__ == "__main__":
    main()
