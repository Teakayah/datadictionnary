# Post-demo implementation plan

Data Portal and Data Dictionary keep their own repositories, UIs, and images. The joint release installs both applications. The proposed Table Data API has its own repository, image, release cycle, and scaling targets. An internal Admin Console provides one place to monitor these applications and run approved admin actions. Data Dictionary owns the catalog metadata, glossary, and lineage. Unity Catalog decides which table data a caller can read.

## Delivery order

Estimates are engineering effort for a developer familiar with the code. Identity-team approvals, a staging workspace, and a Databricks warehouse are dependencies for live validation. The phases use estimates for planning and can overlap where their dependencies allow.

| Order | Workstream | Deliverable and acceptance | Effort |
|---|---|---|---:|
| 0 | Baseline, tests, and architecture review | Record the demo revisions, reconcile open TODOs against both code branches, and publish one test runbook and architecture review pack. Fix joint CI checkout access using a narrowly scoped read credential or an approved cross-repository checkout mechanism. The source-build smoke test runs on a clean runner. | 2–3 days |
| 1A | Portal English and French | Cover every Portal route and dialog, including navigation, search, dashboards, assistant, shelf, admin, validation, notices, empty states, and accessibility labels. Use one canonical message catalog and generate any build-specific copies. A browser can switch EN → FR → EN in place across the supported flows. | 3–5 days |
| 1B | Production sign-in and identity isolation | First prove Entra SSO across Portal and Dictionary on staging. Then complete session isolation, callback and deep-link handling, logout behavior, audience restrictions, and group overage and refresh checks. Test switching users and expired sessions. | 4–7 days |
| 1C | Catalog authorization and release hardening | Close the production and security items in the existing TODO. Prove group/principal mapping, inherited grants, metadata write authorization, and Preview enforcement. Verify policy changes and revocations. Make dependency and image checks blocking once the required baseline passes. | 5–9 days |
| 2A | Branding in Portal Admin | Add a versioned company brand profile with a logo, light and dark palettes, and a System default option. Portal Admin can preview, publish, and restore a profile. Both UIs consume the shared tokens through framework-specific adapters. Verify persistence, role permissions, accessibility, and contrast in both modes. | 4–7 days |
| 2B | Remaining Dictionary backlog | Finish deep links and editorial forms, sync the glossary, and add search pagination and facets. Triage the UI polish, font hosting, optional digest, and older semantic-search items against current branch evidence. Give each open item an owner and acceptance check or record its disposition. | 4–8 days |
| 3A | Separate Table Data API design spike | Prove query-time authorization for one human and one managed workload against a staging Unity Catalog table with a row filter and column mask. Decide the managed identity mapping, warehouse, pagination/export approach, and data classification rules. | 3–5 days |
| 3B | Separate Table Data API release | Deliver a read-only API with authenticated Swagger, bounded pages, and an asynchronous full-table export for allowed data. Demonstrate isolation across callers, resilience across replicas, usable machine examples, audits, and deployment rollback. | 10–15 days |
| 4A | Admin Console overview | Deploy a separate internal UI with an environment selector, app health, deployed versions, sync freshness, access request backlog, API usage, recent failures, and links to existing diagnostics. Validate individual role access and partial outages. | 4–6 days |
| 4B | Admin Console controls | Add a first set of auditable actions for sync jobs, branding, and access request approvals. Each app exposes scoped admin operations and validates the caller at execution. Add API dataset, workload, quota, and export controls as the Table Data API ships. | 5–9 days |
| 4C | API developer onboarding | Configure authenticated discovery, documentation, and access requests through an approved developer portal. Route approvals to the Admin Console and link to existing operational tooling where appropriate. | Scope with the gateway owner |

Start 0 and the identity proof in 1B together. Run Portal localization and the brand profile prototype in parallel with the authorization work. Start 3A early to expose upstream identity constraints, then gate live data delivery on that proof and 1C. Treat a usable API export and a production rollout as separate acceptance decisions. Keep optional or historical Dictionary enhancements in the backlog behind the live security requirements.

Allow **22–39 engineering days** for the platform and existing backlog, **13–20 days** for the API spike and first release, and **9–15 additional days** for the initial Admin Console. Parallel work can shorten the calendar. Start the Console's read-only integration once production sign-in and service health contracts are available. Add API controls after the API publishes those contracts.

## Production authentication

Use Microsoft Entra ID as the identity provider. Start with separate Portal and Dictionary OIDC client sessions under the joint ingress. Reuse the Entra browser session and make protected table links go through the Dictionary sign-in flow automatically, preserving the intended table. The apps use their own client configuration and tokens scoped to the intended API. Store tokens and sessions server-side, isolate them per user, and test callback state, nonce, PKCE where applicable, refresh, logout, MFA prompts, identity switching, and group changes. Keep the joint demo session out of the production profile. [Microsoft Entra OIDC](https://learn.microsoft.com/en-us/entra/identity-platform/v2-protocols-oidc) · [Token validation](https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation)

Run a short proof of concept for a dedicated **OIDC gateway** if shared ingress, idle expiry, or coordinated logout calls for one session across both applications. Use an existing gateway integrated with Entra. Evaluate callback routing and Streamlit WebSocket upgrades, session revocation, high availability, internal-only backends, and validation of gateway-supplied identity. Record the decision in an ADR with the platform and security teams. The demo's synthetic session implementation remains a development test path.

## Bilingual UI and branding

- Inventory every Portal screen and language surface, including API errors rendered to users, toast messages, dynamic labels, plural forms, dates, numbers, and HTML/ARIA metadata. Preserve route, filters, and entered form values when toggling. Support French Canadian formatting where locale-aware values are rendered.
- Define who supplies translations for company-authored descriptions, announcements, dashboard titles, and catalog business terms. Store translations by locale when the source supports them and define a visible fallback policy. Track product UI copy and business content separately in the coverage checklist.
- Store a versioned brand profile per installation initially. Company admins can upload a validated, size-limited logo with alt text, choose a light and dark palette, preview both, publish, and reset. Give Portal Admin and the Admin Console a common brand administration API so both surfaces use one policy and audit trail. Use semantic color tokens and validate contrast for text, focus, badges, disabled controls, charts, and error states. Retain the user's System, Light, or Dark preference across sessions. Use managed storage for the logo and rendering-safe image formats that the team has approved.

## Internal Admin Console

Deploy a separate app on a private route with its own Entra registration, role assignments, and release pipeline. Start with a read-only view scoped to the selected environment. Show the deployed version, health, sync age and last failure, access request backlog, and API throughput, error rates, warehouse saturation, and export queue status as those services become available. Show the time of the last successful update on each panel so an unavailable service is distinguishable from a healthy one.

| Role | Initial Console operations |
|---|---|
| Operations viewer | View health, deployments, sync state, usage, and filtered audit links |
| Service operator | Trigger an approved sync or retry a failed job in an allowed environment |
| Brand administrator | Preview, publish, reset, or restore a versioned company brand profile |
| Access approver | Review and approve requests for datasets within the approver's assigned scope |

The Console calls versioned admin endpoints or links to the owning platform tool. Each service keeps its configuration and persistence, checks the admin's permission against the requested environment and resource, and emits an audit event with the acting identity and outcome. Use correlation IDs for operations across services. Confirm sensitive changes before dispatch, make retries safe, and show each action's result. Restrict credentials, table row content, and raw log access to their designated systems and roles.

Handle staged rollout by exposing each action through its existing application first, then surfacing it in the Console once its authorization and audit contracts are verified. Start with sync retries, brand publishing, and dataset approval queues. Keep developer onboarding in the authenticated API developer portal, with approvals and operator controls in the Console. Use the shared EN/FR messages and branding tokens for the Console UI.

## Separate Table Data API

### Identity and permissions

| Caller | API identity | Warehouse execution |
|---|---|---|
| Human client | Entra delegated scope for this API. Apply MFA or the required authentication strength through Conditional Access. Validate issuer, tenant, audience, signature, expiry, and scope. | Prove a delegated Databricks access flow, such as Entra On-Behalf-Of where the target tenant and resource support it. Execute under the verified user identity and require Unity Catalog data privileges. |
| Machine client | Managed identity or approved federated workload identity. Require an assigned application role for this API, plus a registration linking it to its approved data identity. | Use a supported Databricks workload authentication or federation flow with an explicit least-privilege Unity Catalog principal for that workload. Verify the resolved identity and deny the request if the mapping or credential exchange fails. |

An API scope or app role permits calling the API. Unity Catalog grants and the API dataset policy govern which data can leave the platform. Prove row filters, column masks, and revocation by comparing results to queries run by the same principal. The privileged sync identity and the metadata permission cache stay in the metadata plane. Ensure Preview follows this rule before rolling out live data access. [Entra Conditional Access MFA](https://learn.microsoft.com/en-us/entra/identity/conditional-access/policy-all-users-mfa-strength) · [Delegated and application permissions](https://learn.microsoft.com/en-us/entra/msidweb/authentication/authorization) · [Entra On-Behalf-Of](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow) · [Azure Databricks authentication](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/auth/) · [Unity Catalog filters and masks](https://learn.microsoft.com/en-us/azure/databricks/data-governance/unity-catalog/filters-and-masks/)

### Read contract and scale

- Use versioned table read endpoints for approved catalog, schema, and table combinations. Allow explicitly validated column projections and supported filters. Define a stable page contract over a result snapshot, with opaque cursors tied to the caller and query. Include documented result expiry, retry, cancellation, and typed errors.
- Support the entire **authorized** result through paginated reads and, for large tables, an asynchronous export with a clear status and download flow. Use durable job state, idempotency, authorization checks on each page and download, short-lived artifacts, controlled retention, and audit events. The approval spike determines formats, size limits, throughput targets, expected tenant count, network exposure, and the behavior when a grant changes during an export.
- Keep request replicas stateless and scale them independently of export workers. Use a shared job store and queue for export state. Bound per-caller concurrency, warehouse concurrency, rows, bytes, and run time. Scale against request traffic and queue depth, with backpressure when warehouse capacity is reached. Record identities, table identifiers, outcome, query IDs, volumes, errors, and latency in audit and telemetry. Keep row values and credentials out of logs.
- Deliver a versioned OpenAPI contract and Swagger UI with Entra sign-in. Include caller examples for delegated access and managed identity, permission onboarding, page navigation, and export handling. Contract tests should detect incompatible OpenAPI changes. [Databricks Statement Execution API](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/sql-execution-tutorial)
- Start API management with an approved gateway and an authenticated developer portal if the organization has one. Review Azure API Management for OpenAPI publishing, throttling, and developer onboarding. Send approved management actions through the Admin Console after steward roles and approvals are defined. Keep management roles, dataset policy approvals, and read access independently auditable. [API Management OpenAPI import](https://learn.microsoft.com/en-us/azure/api-management/import-api-from-oas) · [Entra sign-in for the developer portal](https://learn.microsoft.com/en-us/azure/api-management/api-management-howto-aad)

## Test documentation and support

| Layer | Minimum coverage and how it runs |
|---|---|
| Portal baseline | Build with `node scripts/build_frontend.mjs`. Run `python -m pytest tests/ -q` with the dev dependencies and Playwright Chromium installed. Extend locale parity checks, browser role and language journeys, and accessibility checks in both themes. |
| Dictionary baseline | Run `python scripts/auto_ci.py` with the repo requirements. Document the separate browser accessibility and load suites, their fixtures, and when CI runs them. Maintain a cross-persona grant and write-authorization matrix. |
| Joint demo and staging | Document `scripts/check_joint_demo.py` and the handoff browser scripts, source revisions, Docker and Helm startup, clean volumes, persistence, and install/upgrade/rollback. Record build logs, test results, and failure diagnostics. Seed synthetic data for repeatable automation. Run tenant-specific identity and warehouse tests in staging. |
| Table Data API | Cover schema and contract, wrong token tenant/audience, revoked grant, managed identity without role, inaccessible table, row filters and masks, cursor ownership, cross-replica requests, concurrent exports, timeout, cancellation, and cleanup. Run fault and load tests before setting or changing quotas. |
| Admin Console | Exercise allowed and denied roles and environment scopes, stale status, partial outage, action retry and idempotency, audit correlation, branding rollback, and EN/FR and light/dark accessibility. |

The runbook should identify a maintainer per suite, prerequisites, fixtures, commands, artifacts, expected failure modes, and how to reproduce failures. Make CI produce readable reports, Playwright traces on failures, and release evidence tied to exact image digests. Assign every quarantine or flaky test an owner and a follow-up. Track acceptance and sign-off evidence in the [engineering TODO](../TODO.md).

## Review decisions and diagrams

The first architecture review should agree the production identity boundary, upstream user and workload delegation, where branding is stored, data export scope and retention, and which admin actions each service can expose safely. The proposed context, deployment, sign-in, data request, and Admin Console flows are in the [architecture diagram pack](post-demo-architecture-diagrams.md).
