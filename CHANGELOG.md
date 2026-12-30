# Changelog

## Unreleased

- Added a container for a [hosted demonstration](docs/hosted-demo.md) with a landing page, a guided walkthrough and a populated workspace. Each visitor gets a separate temporary PostgreSQL server. Not yet deployed.
- Added an [Azure Container Apps guide](docs/hosted-demo-deployment.md) and template. The local demo and the public INV-104 page keep their existing behavior.

## 0.2.0

[Release notes and upgrade guidance](docs/releases/v0.2.0.md)

- Added a local interactive operations dashboard with guided and populated synthetic businesses, a manager and a restricted observer.
- Added PostgreSQL-backed purchasing, physical receiving, delivery closure, supplier reconciliation, dispatch and inspected returns. Stock and discrepancies can be reconstructed from posted records.
- Added signed operator permissions, warehouse scope, transactional posting, guarded concurrent withdrawals and recovery after a lost acknowledgement.
- Corrected receiving defaults on multiline invoices. Standardized temporary codes across launcher, browser and server. OpenAPI now reads the project version.
- Expanded CI and regression coverage with isolated PostgreSQL, operational JavaScript tests and separate browser acceptance. The public static preview remains independent.

## 0.1.0 · Receiving reconciliation dashboard

The existing `v0.1.0` tag at `32f0cc4` documents the [INV-104 dashboard](README.md#follow-invoice-inv-104). Six read-only states follow a supplier bill, two deliveries, closure, a sale and a return. The Python build produces standalone HTML for the static website.
