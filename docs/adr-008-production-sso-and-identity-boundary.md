# ADR 008 — Production SSO and Identity Boundary

**Status:** Accepted  
**Date:** 2026-12-01  
**Deciders:** Platform, Identity, and Security teams

---

## Context

In the joint showcase deployment, Data Portal and Data Dictionary share a synthetic demo handoff mechanism (`DD_DEMO_HANDOFF_*`) suitable only for `ENVIRONMENT=development` with `ENABLE_MOCK_AUTH=true`. In production, both applications run behind a shared ingress with Microsoft Entra ID as the authoritative identity provider.

During security review, three identity-boundary risks were identified in the metadata plane:
1. **Shared MSAL token cache (`@st.cache_resource`)**: Sharing a single `ConfidentialClientApplication` across all Streamlit sessions risked cross-user token/account leakage in `acquire_token_silent()`, exacerbated by an `accounts[0]` fallback when `user_email` was empty.
2. **Direct API-token forwarding to Microsoft Graph**: On Entra groups overage (`_claim_names.groups`), `src/api/auth.py` previously forwarded the incoming API-audience JWT directly to Graph `/me/getMemberObjects`, and cached empty failures in Redis for 1 hour.
3. **UC principal vs. Entra Group OID mismatch**: Unity Catalog grants frequently reference UC group display names or broad built-in groups (`account users`), whereas Entra tokens emit Group Object IDs (`oid`).

## Decision

1. **Per-session MSAL isolation (`src/auth.py`)**:
   - Eliminate `@st.cache_resource` from `get_msal_app()`. Build `ConfidentialClientApplication` per call/session backed by a `msal.SerializableTokenCache` stored exclusively in `st.session_state["_msal_token_cache"]`.
   - Look up cached accounts strictly by `home_account_id` or `oid` (no `accounts[0]` fallback when identity is absent), bust the OID Graph cache on silent refresh, and re-resolve groups.
   - Preserve deep-link parameters (`?tab=...&table=...`) across OIDC login redirects and restore them post-callback after validating `state`, `nonce`, `aud`, and `iss`.
2. **OAuth2 On-Behalf-Of & JWKS rotation (`src/api/auth.py`)**:
   - Protect JWKS refresh with an `asyncio.Lock` (`_get_jwks(force_refresh=False)`) and retry once on an unknown `kid` header to handle Entra key rotation cleanly.
   - Exchange API-audience JWTs for Graph tokens via OAuth2 OBO (`urn:ietf:params:oauth:grant-type:jwt-bearer`, scope `https://graph.microsoft.com/.default`) or configured app-only `client_credentials`. Validate `@odata.nextLink` starts with `https://graph.microsoft.com/` (capped at 50 pages) and never cache errors in Redis.
3. **UC principal reconciliation (`scripts/sync_metadata.py`)**:
   - Add `principal_mappings` (`entra_oid`, `uc_principal`, `principal_type`) loaded from `ENTRA_UC_PRINCIPAL_MAP_PATH` / `ENTRA_UC_PRINCIPAL_MAP_JSON`.
   - Reconcile inherited grants across catalog (`USE CATALOG`/`SELECT`/`ALL PRIVILEGES`), schema (`USE SCHEMA`/`SELECT`/`ALL PRIVILEGES`), and table (`SELECT`/`BROWSE`) while preserving explicit privilege distinctions and gating `account users` behind `ALLOW_UC_ACCOUNT_USERS_GRANT=false`.

## Consequences

- **Positive**: Zero cross-session token bleed in Streamlit; compliant OBO Graph exchange; deterministic UC-to-Entra authorization boundary; deep-linked URLs survive Entra sign-in.
- **Negative**: Requires `CLIENT_SECRET` (or federated credential) on `dd-api` for OBO group overage and an explicit `ENTRA_UC_PRINCIPAL_MAP_*` mapping where UC group names differ from Entra OIDs.
