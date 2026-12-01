# Joint deployment plan for Data Portal and Data Dictionary

## Implementation status

The implementation is in the local Dictionary joint-demo checkout and the Portal `demo/joint-deployment` branch. The Compose demo builds both apps from source. The parent Helm chart provides a showcase profile for locally built images and a production profile for digest-pinned registry images. CI workflows cover the Docker and Kubernetes showcase lifecycle and preparation of a production release from an approved image pair.

Local checks verified the five personas against 2,400 tables, authorized and denied table details, Dictionary links, and Portal preference persistence across a restart. Both Compose configurations validated and both Helm profiles passed strict lint and rendering. The first container build, Windows Compose startup, Kubernetes install and rollback, and release workflow run still need runtime verification. The paired Portal uses its API-only catalog path for signed-in users and shows an unavailable notice during role simulation or a Dictionary API outage.

## Release design

Portal and Dictionary have separate Git repositories, Dockerfiles, container images, health checks, and user interfaces. Keep the joint deployment files in Data Dictionary alongside its existing Compose file and Helm chart.

**Demo workflow.** After cloning Dictionary, run one PowerShell command on the Windows VM. The proposed launcher reuses an existing Portal checkout or clones the compatible Portal revision recorded in Dictionary. It reports the two source revisions and uses each checkout as a local Docker build context. Compose builds both application images, reuses the Dictionary image for its UI and API, and starts the stack. Docker can pull public base images and third-party services such as Redis. For a Kubernetes demo, build from the same source checkouts and load both images into the local cluster's Linux nodes before installing the showcase chart.

**Production workflow.** Release CI builds and scans the two application images from tagged source, publishes them to the release registry, and tests the exact pair. A release manifest records both image digests and chart versions. The production Helm installation pulls the recorded digests. Rollback selects the previous tested manifest.

Portal owns Power BI workspaces, dashboards, and Portal preferences. Dictionary owns Unity Catalog metadata, group grants, and the synthetic catalog. Use the existing Dictionary API as the boundary between the apps. Give Portal its own writable storage. For the demo, seed the synthetic catalog once and let the Dictionary UI and API read that snapshot. Keep any mutable Dictionary user data under an explicit writer and check that the API can read details while the UI is running.

## Implementation and estimates

Estimates are engineering days for one engineer familiar with both projects. Docker and Kubernetes are successive milestones.

| Phase | Deliverable | Effort |
|---|---|---:|
| 1. Shared data and personas | Define Finance, Research, HR, IT, and Admin once in Dictionary. Use those identities in both demo sign-in screens and the API. Point listing, searching, and table details at the same 2,400-table catalog. Align permissions for each view and support authorized links from Portal into Dictionary. | 2–3 days |
| 2. Windows Docker demo | Add the source checkout launcher and Compose build contexts. Build both Linux application images on the VM, seed the catalog once, and verify a clean start, a rebuild after pulling source changes, and a restart. Deliver a one-command quickstart. | 1–2 days |
| 3. Kubernetes release | Package both existing Helm charts under one parent chart. Assign ownership for ingress, service names, configuration, credentials, and volumes. Exercise the showcase profile with locally built images and the production profile with digest-pinned release images. Test installation and an upgrade on a clean cluster with Linux nodes. Provide port-forward access for clusters without ingress. | 1–2 days |
| 4. Release and security evidence | Run the cross-app tests against the release images. Record image digests, scan results, permission tests, deployment instructions, and a tested rollback to the previous compatible pair. | 1 day |

**Milestones.** Budget 3–5 days for the Windows demo and 5–8 days total for both deployment targets and the review package. Security-team review time and live Entra/Databricks environment provisioning are external dependencies. The estimate assumes separate sign-in screens and a working Windows Linux-container runtime.

## Integration details that affect the estimate

- Portal already calls the Dictionary API, but some paths fall back to its own synthetic data. Its shared-file query caps results at 200, and the offline detail path uses Portal-local tables. In the paired deployment, make Dictionary authoritative across list, search, and detail. On an outage, show a catalog-unavailable state and keep Portal's Power BI content usable.
- Dictionary's current Docker demo seeds the large catalog inside the UI container. Its optional API has a different demo configuration, and the Kubernetes showcase chart uses the small fixture. Establish a single source for the seed before testing cross-app parity.
- Make table discovery and schema browsing explicit. Dictionary Search includes individually shared tables. Catalog and Health also require catalog and schema access. Test each Portal surface against the corresponding Dictionary rule. Verify identity forwarding and admin role preview with the selected persona's effective access.
- Portal currently generates links with a table name in the URL. Dictionary must resolve that fully qualified name after sign-in and check access before rendering details. A different signed-in persona in the second app must receive its own permissions.
- Both charts can configure ingress. Choose one owner for the public routes and test Portal at the root and Dictionary under its path, including Streamlit WebSockets. Check service names, persistent-volume access modes, and network policies on the target cluster. Keep demo authentication confined to development.

## Acceptance criteria

1. From a fresh Dictionary clone on Windows, one documented demo command obtains the Portal source, builds both application images locally, and starts both UIs. The test runs with access to Git, public base images, and dependencies but without access to published Portal or Dictionary images. The Kubernetes showcase runs the locally built pair. A production Helm install pulls the two approved image digests.
2. All five personas can sign in. Automated tests compare the actual fully qualified table names across corresponding views, including shared tables, restricted schemas, and old or unauthorized deep links. Admin can reach all 2,400 tables across result pages.
3. A Portal link opens the intended Dictionary table. A denied request or Dictionary outage never returns Portal's fallback sample catalog. Changes to Portal preferences survive a restart.
4. A fresh install, upgrade, and rollback pass smoke tests for both apps. CI records the tested pair. The deployment guide lists ports, persistence, required cluster capabilities, and the differences between showcase and live identity configuration.
