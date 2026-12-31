# Changelog

## Unreleased

- Added a container for a [hosted demonstration](docs/hosted-demo.md) with a landing page, a guided walkthrough and a populated workspace. Each visitor gets a separate temporary PostgreSQL server.
- Added an [Azure Container Apps guide](docs/hosted-demo-deployment.md) and template. The local demo and the public INV-104 page keep their existing behavior.
- Extended the Cloudflare Worker to serve the demonstration and the INV-104 report from [one address](docs/branded-hosting.md). The report moves from `/` to `/index.html` and keeps its own origin and policy.
- Start limits count each visitor separately when requests arrive through the Worker, using an address the Worker proves with a shared key.
- Replacing a workspace reserves its slot and its start before the old one closes, so concurrent visitors cannot exceed the limits or take the slot.
- Ending a demonstration waits for confirmation and offers a retry when none arrives.
- The landing page mentions an earlier workspace once, and only after an unfinished visit. A trailing slash no longer redirects to the internal host name.
- Corrected the Container Apps template. It no longer sets a shutdown period or a custom domain, which the deployed environment type does not support.

## 0.2.0

[Release notes and upgrade guidance](docs/releases/v0.2.0.md)

- Added a local interactive operations dashboard with guided and populated synthetic businesses, a manager and a restricted observer.
- Added PostgreSQL-backed purchasing, physical receiving, delivery closure, supplier reconciliation, dispatch and inspected returns. Stock and discrepancies can be reconstructed from posted records.
- Added signed operator permissions, warehouse scope, transactional posting, guarded concurrent withdrawals and recovery after a lost acknowledgement.
- Corrected receiving defaults on multiline invoices. Standardized temporary codes across launcher, browser and server. OpenAPI now reads the project version.
- Expanded CI and regression coverage with isolated PostgreSQL, operational JavaScript tests and separate browser acceptance. The public static preview remains independent.

## 0.1.0 · Receiving reconciliation dashboard

The existing `v0.1.0` tag at `32f0cc4` documents the [INV-104 dashboard](README.md#follow-invoice-inv-104). Six read-only states follow a supplier bill, two deliveries, closure, a sale and a return. The Python build produces standalone HTML for the static website.
