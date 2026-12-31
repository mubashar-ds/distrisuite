# Decision proposal for public operational access

**Superseded by an implementation.** The [hosted demonstration](hosted-demo.md) follows this proposal and records its chosen design, measurements and limits. [Branded hosting](branded-hosting.md) covers its public address. The original proposal is kept below for its reasoning.

Keep the [public INV-104 dashboard](https://distrisuite.mubashar.tech/) available as read-only HTML. Keep [interactive operations](../demo/README.md) on loopback. A future hosted experience needs independent visitor workspaces and a measured operating budget before a provider or deployment configuration can be chosen.

## Proposed visitor choices

| Choice | Experience |
| --- | --- |
| Explore live demonstration | Open a fresh synthetic business with the populated catalogue, two warehouses and posting rights limited to that workspace. |
| Follow guided walkthrough | Start a separate empty warehouse with the INV-PK-001 catalogue and step-by-step prompts. |
| Explore engineering | Read the case study, architecture, tests and release notes without starting a database workspace. |

No public operational routes exist today. Keep the [Worker](../infra/cloudflare/README.md) and [static origin](../infra/README.md) independent. The current Worker accepts only static reads and blocks scripts and forms. A separately reviewed application origin could host the interactive choices without weakening that policy.

## Reuse and replace

Reuse the [frontend](../web/operations/), validated FastAPI contracts, business services, SQLAlchemy mappings and database guards. Test browser storage, HTTPS, same-origin requests, cache controls and the recovery journal under the new session model.

The [launcher](../demo/__main__.py) assumes a trusted terminal, one operator and a fixed loopback host. [Setup](../demo/setup.py) clears process environment settings, starts a native [test cluster](../integration/cluster.py) and uses [integration onboarding](../integration/onboarding.py). [The demo issuer](../demo/server.py) installs process-wide policy from [test identities](../integration/identities.py). [Seeding](../demo/populated.py) uses HTTPX in process. Exposing that process would share operator authority and data between visitors, couple availability to a foreground process and leave no independent visitor expiry or cleanup boundary.

## Conditions for a hosted pilot

1. **Admit a visitor.** Enforce rate limits and a cap on active and provisioning workspaces before allocating resources. Issue a short-lived visitor identity. Bind its permitted business, warehouses, actions and session lifetime on the server. Reject foreign references and replay keys even when a visitor changes URLs or browser state.
2. **Provision synthetic data.** Use a separate privileged provisioning process with a unique workspace identifier and an explicit lifecycle record. Close setup privileges before use. Compare separate databases and restricted logins with shared storage plus independently enforced row policies. Test pooled connection reuse, view and trigger behavior, concurrent cross-workspace reads and writes, and replay after reassignment. Application filters alone are insufficient.
3. **Bound operation.** Require authenticated, encrypted database connectivity and verify PostgreSQL version, migration roles, transaction pooling behavior, advisory locks, timeouts and connection limits. Measure initialization time, history reads and concurrent submissions. Bound request volume, workspace size and lifetime. Account for idle compute, storage, logs and network costs. Reject new work or offer the static preview when capacity or budget is exhausted.
4. **Expire safely.** Apply idle and absolute expiry. Deny new requests, invalidate access and drain in-flight work. Resolve the workspace by recorded owner and generation before deletion. Retry failed cleanup idempotently, quarantine mismatches and alert on orphans. Never recycle a workspace with unresolved state. Keep real data out of seeds, logs and retained snapshots.
5. **Observe the service.** Emit structured request IDs, opaque workspace IDs, actions, status, latency and retry outcomes. Exclude tokens, codes, bodies and raw idempotency keys. Monitor liveness, readiness, schema compatibility, pool pressure, failed provisioning, error rates, cleanup backlog and spend. Test alerts and failure recovery.
6. **Release independently.** Rehearse compatible migrations and restore in isolation. Validate the candidate with two simultaneous visitors, lost acknowledgements and expiry during a write. Roll out gradually. On failure, pause admission, drain writes and revert to a compatible application build or retire disposable workspaces after ownership checks. Keep static access available throughout.

Choose a topology only after recording compatibility results, measured resource usage, cost ceilings, isolation evidence and a tested rollback. Deployment and changes to public navigation require a separate decision.
