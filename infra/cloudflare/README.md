# DistriSuite Worker

This Worker serves everything at [distrisuite.mubashar.tech](https://distrisuite.mubashar.tech/).
It has no runtime dependencies. [Branded hosting](../../docs/branded-hosting.md)
explains the design and how to deploy it.

| File | Responsibility |
| --- | --- |
| `worker.mjs` | Host, path, method and HTTPS checks |
| `application.mjs` | Forwards listed requests to the hosted demonstration |
| `report.mjs` | Serves the INV-104 report from Azure Storage |
| `bounded.mjs` | Size limits and deadlines used by both |

## Request flow

1. Accept only the exact public host. Anything else returns 421.
2. Accept only listed paths. Others return 404, and other methods return 405 with
   `Allow`. Neither reaches Azure, so scanners cannot wake the application.
3. Redirect pages and files requested over HTTP with 308 to the same path on HTTPS,
   without the query. Refuse visitor and business requests sent over HTTP.

### INV-104 report

`/index.html` accepts GET and HEAD. The Worker issues a fresh request to one fixed
Azure Storage address and copies only the method. It requires a 200 HTML response
within five seconds and at most 256 KiB (262,144 bytes), counted as the bytes arrive.
A failure returns a generic 502 without partial HTML. The policy allows the report's
inline CSS and blocks scripts, forms and framing. This path does not depend on the
demonstration.

### Demonstration

| Paths | Methods |
| --- | --- |
| `/`, `/demo`, `/example` and the listed scripts, styles and images | GET, HEAD |
| `/visitor/session` | GET, POST |
| `/visitor/end` | POST |
| `/api/v1/businesses/{id}/...` | GET, POST |

- **Origin.** A POST needs exactly `Origin: https://distrisuite.mubashar.tech`. Reads
  with a different origin, and visitor or business reads that the browser marks as
  coming from another site, are refused.
- **Request.** Built from scratch. It can carry the session cookie, `X-Workspace`,
  `Idempotency-Key`, a JSON body and the business query. Other cookies, `Authorization`
  and forwarding headers are left out. The `Origin` sent to Azure names the Azure host.
- **Size.** 1 KiB for a visitor command, 128 KiB for a business document and 2 MiB for
  a response. An upload has 15 seconds.
- **Response.** Requires the expected media type. Only content type, request ID, retry
  delay and one correctly protected session cookie are kept. Redirects, platform pages
  and other failures become a short page or a JSON code that names no infrastructure.
- **Deadline.** 60 seconds, to cover a cold start. The Worker never repeats a request.
  A posting without a usable reply returns `RESULT_UNCONFIRMED`, and the browser keeps
  it for a retry with the same key.
- **Visitor address.** Sent only when starting a workspace, together with `PROXY_KEY`.

New files in `web/hosted` or `web/operations` must be added to `publicPaths`. A test
compares the two.

## Local setup and tests

Use Node.js 26 and npm. The unit tests need no installation or cloud account.

```sh
cd infra/cloudflare
npm test
```

They mock both origins and simulate time. To run the Worker in its real runtime
with the container, use the
[branded checks](../../docs/hosted-demo.md#check-it-locally).

## Wrangler dry run

`npm ci` installs Wrangler 4.177.0 from `package-lock.json`. The dry run bundles
the Worker without publishing it.

```sh
npm ci
npx --no-install wrangler deploy --dry-run
```

`wrangler.jsonc` targets only `distrisuite.mubashar.tech` as a custom domain.
The `workers.dev` endpoint and preview URLs are disabled. A deployment stops
if the `PROXY_KEY` secret is missing. Keep its value, other credentials and
account IDs out of the configuration. `wrangler secret put` is a live change, because
it deploys a new version immediately. Git ignores `.wrangler/`, `.dev.vars` and
`.dev.vars.*`.

## Limits

Both Azure origins remain publicly reachable outside these policies. Keep their
content synthetic. Local tests do not verify public routing, headers added by
Cloudflare, TLS or live Azure responses.
