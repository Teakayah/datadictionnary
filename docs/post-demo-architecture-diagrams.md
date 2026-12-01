# Architecture review diagrams

These diagrams describe the proposed production architecture. The current joint demo builds Portal and Dictionary from separate repositories, shares the synthetic catalog, and uses a development-only session. Review the decisions and dependencies in the [implementation plan](post-demo-implementation-plan.md).

## 1. System context and ownership

```mermaid
flowchart LR
    Staff["Interactive users"]
    Jobs["Machine clients"]
    Admin["Company admins and API stewards"]
    Console["Internal Admin Console"]
    Entra["Microsoft Entra ID"]
    Reports["Power BI"]
    UC["Databricks Unity Catalog and SQL warehouse"]
    subgraph Suite["Joint Portal and Dictionary release"]
        Portal["Data Portal UI and backend"]
        Dictionary["Data Dictionary UI"]
        Metadata["Dictionary metadata API"]
        Brand["Brand profiles and logo assets"]
    end
    subgraph Data["Separate Table Data API release"]
        Gateway["API gateway"]
        Reader["Table Data API"]
    end
    Staff --> Portal
    Staff --> Dictionary
    Staff --> Gateway
    Jobs --> Gateway
    Admin --> Console
    Staff --> Entra
    Jobs --> Entra
    Portal -.->|"OIDC client"| Entra
    Dictionary -.->|"OIDC client"| Entra
    Console -.->|"OIDC and admin roles"| Entra
    Console -->|"Scoped admin operations"| Portal
    Console -->|"Scoped admin operations"| Dictionary
    Console -->|"API management"| Reader
    Portal --> Reports
    Portal --> Metadata
    Dictionary --> Metadata
    Portal --> Brand
    Dictionary --> Brand
    Metadata -->|"Metadata sync and query cache"| UC
    Gateway --> Reader
    Reader -->|"Queries under approved data identity"| UC
```

Portal owns reporting discovery, preferences, and the brand profile. Dictionary owns metadata presentation and catalog synchronization. The Table Data API serves governed table rows through its own release, audit trail, warehouse limits, and access policy. The Console brings together admin visibility and actions. Each application evaluates admin permissions for its own resources.

## 2. Deployment and scaling

```mermaid
flowchart TB
    Browser["Browser"]
    Clients["API clients and workloads"]
    Ingress["Joint HTTPS ingress"]
    ApiGateway["Table Data API gateway"]
    subgraph Joint["Kubernetes joint application release"]
        Portal["Portal service"]
        Dictionary["Dictionary UI service"]
        Metadata["Dictionary metadata API"]
        Mutable["Managed mutable stores and brand profile"]
        Snapshot["Read-only catalog snapshot"]
        Sync["Metadata sync workload"]
    end
    subgraph API["Independently deployed Table Data API"]
        Stateless["Stateless request replicas"]
        Queue["Durable export job state and queue"]
        Workers["Export worker replicas"]
        Results["Protected, expiring export artifacts"]
        Audit["Audit and metrics"]
    end
    SQL["Databricks SQL warehouse"]
    Browser --> Ingress
    Ingress --> Portal
    Ingress --> Dictionary
    Portal --> Metadata
    Portal --> Mutable
    Dictionary --> Mutable
    Dictionary --> Snapshot
    Metadata --> Snapshot
    Sync --> Snapshot
    Sync --> SQL
    Clients --> ApiGateway
    ApiGateway --> Stateless
    Stateless --> SQL
    Stateless --> Queue
    Queue --> Workers
    Workers --> SQL
    Workers --> Results
    Stateless -->|"Authorize downloads"| Results
    Stateless --> Audit
    Workers --> Audit
```

Keep existing single-writer workloads at safe replica counts until the mutable-store migration and concurrency tests are complete. Scale the Table Data API request replicas independently of export workers and bound upstream SQL concurrency. API Management or an approved equivalent can provide the gateway and developer portal.

## 3. Production Portal-to-Dictionary sign-in

```mermaid
sequenceDiagram
    actor User
    participant P as Data Portal
    participant E as Entra identity provider
    participant D as Data Dictionary UI
    participant M as Catalog authorization
    User->>P: Sign in
    P-->>User: Redirect to Entra
    User->>E: Authenticate and satisfy tenant policy
    E-->>P: Authorization code via browser callback
    P->>E: Exchange code and validate identity
    P-->>User: Set Portal session
    User->>D: Open a table link from Portal
    D-->>User: Redirect to Entra with linked-table intent
    User->>E: Reuse existing Entra browser session
    E-->>D: Dictionary authorization code via browser callback
    D->>E: Exchange code and validate identity
    D->>M: Resolve table and check caller permissions
    M-->>D: Allowed metadata or access denied
    D-->>User: Set Dictionary session and show the authorized result
```

Use this as the staging baseline. A gateway prototype should demonstrate the same linked-table authorization and address coordinated logout, revocation, session expiry, and Streamlit WebSockets. Entra can require further verification when tenant or application policy demands it. [Microsoft Entra OIDC](https://learn.microsoft.com/en-us/entra/identity-platform/v2-protocols-oidc)

## 4. Governed table reads and full-result export

```mermaid
sequenceDiagram
    actor Caller as Human or managed workload
    participant E as Entra ID
    participant G as API gateway
    participant A as Table Data API
    participant Q as Export queue and worker
    participant W as Databricks SQL and Unity Catalog
    Caller->>E: Request a token for the Table Data API
    alt Interactive user
        E-->>Caller: Delegated token after MFA policy
    else Managed workload
        E-->>Caller: Application token with assigned role
    end
    Caller->>G: Request a page or export
    G->>A: Forward authorized request
    A->>A: Validate token, dataset policy, and limits
    alt Bounded page
        A->>W: Execute using verified downstream data identity
        W-->>A: Apply table grants, row filters, and masks
        A-->>Caller: Authorized page and caller-bound cursor
    else Full-result export
        A->>Q: Record approved job and identity reference
        A-->>Caller: Job ID and status URL
        Q->>W: Obtain and use approved execution identity
        W-->>Q: Return authorized results
        Caller->>A: Poll status and request download
        A->>A: Recheck identity, access, and artifact expiry
        A-->>Caller: Deliver authorized results
    end
```

The data identity at query time and for a delayed export is the central architecture decision. Verify the human and workload paths with staging grants, row filters, column masks, caller isolation, and grant revocation. Keep access decisions and the effective warehouse identity visible in audit evidence. [Unity Catalog filters and masks](https://learn.microsoft.com/en-us/azure/databricks/data-governance/unity-catalog/filters-and-masks/) · [Azure Databricks authentication](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/auth/)

## 5. Admin Console boundaries

```mermaid
flowchart LR
    Admin["Authorized admin"]
    Entra["Entra admin app roles"]
    subgraph Private["Private admin access"]
        Console["Admin Console"]
        Monitor["Health, versions, usage, and audit summaries"]
    end
    subgraph Owners["Application-owned admin APIs"]
        Portal["Portal<br/>Brand profiles and access requests"]
        Dictionary["Dictionary<br/>Catalog sync and stewardship"]
        DataAPI["Table Data API<br/>Dataset approvals, workloads, and limits"]
    end
    Audit["Central audit trail"]
    Admin -->|"Select environment and sign in"| Console
    Entra -->|"Scoped identity and roles"| Console
    Console -->|"Read status and link to diagnostics"| Monitor
    Console -->|"Scoped admin action"| Portal
    Console -->|"Scoped admin action"| Dictionary
    Console -->|"Scoped admin action"| DataAPI
    Portal -->|"Actor, resource, and outcome"| Audit
    Dictionary -->|"Actor, resource, and outcome"| Audit
    DataAPI -->|"Actor, resource, and outcome"| Audit
```

Version, health, and usage summaries support the first release. Write controls follow once each application has a scoped endpoint and an audit record. The Console displays partial outages and stale status for the affected service. Each service checks the admin's role, environment, and target resource before applying an action.
