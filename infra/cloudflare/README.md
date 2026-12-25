# DistriSuite dashboard Worker

This ES module serves the [public synthetic dashboard](https://distrisuite.mubashar.tech/)
and has no runtime dependencies.

## Request flow

1. Accept only `/` and `/index.html`. Other paths return 404. Other methods
   on these paths return 405 with `Allow: GET, HEAD`.
2. Redirect HTTP requests with 308 to the same path on
   `https://distrisuite.mubashar.tech`. Discard the query and ignore the incoming host.
3. For HTTPS, issue a fresh GET or HEAD to
   `https://distridemoxlyym7rfg3qmg.z1.web.core.windows.net/index.html`.
   Only the method comes from the visitor. No request headers, credentials,
   cookies or query parameters are copied.
4. Require a 200 HTML response. Redirects, other statuses, unexpected media types,
   read errors and timeouts return a generic 502. The five-second deadline covers
   both headers and body. HEAD responses have no body, including errors.
5. Reject a `Content-Length` above 256 KiB (262,144 bytes) before reading the
   body. For GET, also count bytes as each chunk arrives, even if the header
   is missing or inaccurate. Exactly 256 KiB is allowed. On overflow, cancel
   the stream and return 502 without sending partial HTML. HEAD checks only
   the headers.
6. Return the original HTML bytes with a fresh set of headers. The CSP allows
   the dashboard's inline CSS and blocks scripts, forms and framing. The Worker
   also sets host-only HSTS for one year, nosniff, framing denial, no-referrer
   and a policy disabling camera, microphone and geolocation.

## Local setup and tests

Use Node.js 26 and npm. From the repository root, run the offline tests
without installing Wrangler.

```sh
cd infra/cloudflare
npm test
```

The tests use mocked fetch and simulated timers. CI runs the same suite from
the repository root with `node --test infra/cloudflare/worker.test.mjs`.

## Wrangler dry run

From `infra/cloudflare`, use `npm ci` for a clean install of Wrangler 4.177.0
and its dependencies from `package-lock.json`. The dry run bundles the
Worker without publishing it.

```sh
npm ci
npx --no-install wrangler deploy --dry-run
```

`wrangler.jsonc` targets only `distrisuite.mubashar.tech` as a custom domain.
The `workers.dev` endpoint and preview URLs are disabled. Keep credentials
and account IDs out of the configuration. Git ignores local `.wrangler/`
state, `.dev.vars` and `.dev.vars.*`. Tests require no cloud authentication.

## Limits

The Worker reserves a 256 KiB buffer per GET while reading the dashboard.
It trusts the fixed origin's HTML and has no fallback copy. Azure remains publicly
accessible directly, outside these response policies. Keep the content synthetic.

The offline tests and dry run do not verify public routing, platform-added
headers, TLS or live Azure responses.
