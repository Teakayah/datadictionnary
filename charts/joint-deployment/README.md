# Deploy Data Portal and Data Dictionary together

Run these commands from the Dictionary checkout, with a compatible Portal checkout alongside it. Packaging uses the Helm charts in both repositories and includes the Dictionary demo persona manifest. Use `--portal-path` if the Portal checkout is elsewhere.

```powershell
python scripts/package_joint_chart.py
```

## Showcase on Kubernetes

Use a single Linux node with a default StorageClass that provisions ReadWriteOnce claims. The catalog seed Job, Dictionary UI, and Dictionary API use one claim. Portal uses its own claim. For multiple nodes, use a shared storage class with ReadWriteMany and override the Dictionary claim access mode.

Build the application images locally with Docker in Linux container mode and load them into your cluster. These commands use a Kind cluster named `joint`.

```powershell
docker compose -f compose.joint-demo.yml build dd-seed dd-portal
kind load docker-image --name joint joint-demo-dictionary:local joint-demo-portal:local
helm upgrade --install joint ./joint-deployment-0.1.0.tgz --namespace joint-demo --create-namespace -f charts/joint-deployment/values-showcase.yaml --wait --wait-for-jobs --timeout 10m
```

Start each port-forward in a separate terminal. Open Portal at `http://localhost:8000` and Dictionary at `http://localhost:8501`. The five demo personas see the shared 2,400-table catalog. Use free local ports 8000 and 8501 for the Portal handoff URL.

```powershell
kubectl -n joint-demo port-forward svc/dd-portal-app 8000:8501
kubectl -n joint-demo port-forward svc/dd-app 8501:8501
```

To check persona, search, and detail parity, forward the internal Dictionary API and Portal API in separate terminals. Use Compose for the complete browser handoff with same-origin API routing.

```powershell
kubectl -n joint-demo port-forward svc/dd-api 8080:8080
kubectl -n joint-demo port-forward svc/dd-portal-api 18000:8000
python scripts/check_joint_demo.py --portal http://127.0.0.1:18000
```

The `Verify joint deployment` workflow builds both apps and exercises Compose startup and recreation plus the Kubernetes showcase install, upgrade, and rollback. It uses the exact source revisions logged in the workflow. A private Portal repository requires an Actions secret named `PORTAL_READ_TOKEN` with read access to Portal.

## Production release

Copy [the production values example](values-production.example.yaml). Use the actual registry repository and approved SHA-256 digest of each image, the site's DNS name and IngressClass, a ReadWriteMany-capable Dictionary storage class, and the site's TLS issuer or existing TLS Secret. Set each chart's registry pull secret fields if the images require authentication. The example uses separate HTTPS hosts for the two apps. Portal reaches the Dictionary API over the internal `dd-api` Service. The matching pod selectors use the chart names and Helm release label. Update the selectors if you change `nameOverride`.

Follow the transport migration guide in `data-platform-common/charts/platform-app/README.md` before upgrading. Supply site-specific outbound HTTPS destinations, internal certificates, Redis credentials, and CA trust. Configure Portal values under `data-portal.platform-app`. Set both charts’ `auth.tenantId` and `auth.clientId`, provide the Dictionary `dd-secrets` and Portal `portal-auth` secrets, and configure warehouse access separately. Set Portal and Dictionary API to accept the same API audience. Register the two browser redirect URIs with the respective Entra applications. Dictionary UI and sync workloads own mutable Dictionary storage. The API uses in-memory override tables and reads the catalog snapshot, so local UI overrides are outside the API view until reflected in the snapshot.

```powershell
helm upgrade --install joint ./joint-deployment-0.1.0.tgz --namespace data-platform --create-namespace -f joint-site-values.yaml -f images.values.json --wait --timeout 10m
helm history joint -n data-platform
```

Store the packaged chart, source revisions, both image digests, and security scan evidence together for each approved release. To roll both deployments back to a previously approved Helm revision, supply that revision from `helm history`.

```powershell
helm rollback joint <previous-revision> -n data-platform --wait --timeout 10m
```

The `Prepare joint production release` workflow takes two published GHCR digests and the Portal chart revision. It pulls that pair, blocks on fixable high or critical image findings, runs the catalog smoke test against the exact images, and archives the chart, image override file, chart source revisions, and verification results. Use the archived `images.values.json` as the final values file alongside the site's values when installing. For restricted GHCR packages, grant the workflow read access or configure `JOINT_REGISTRY_READ_TOKEN`.
