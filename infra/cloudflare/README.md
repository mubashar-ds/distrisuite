# DistriSuite dashboard Worker

This dependency-free ES module serves the public synthetic dashboard at
`distrisuite.mubashar.tech` once the Worker and custom domain are configured.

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

## Offline tests

Run from the repository root with a recent Node.js release (tested on Node 26).

```sh
node --test infra/cloudflare/worker.test.mjs
```

The tests use built-in Web APIs, mocked fetch and simulated timers. They need
no package installation, network access or credentials.

## Limits

The Worker reserves a 256 KiB buffer per GET while reading the dashboard.
It trusts the fixed origin's HTML and has no fallback copy. Azure remains publicly
accessible directly, outside these response policies. Keep the content synthetic.

Local tests do not exercise Cloudflare's runtime, platform-added headers, DNS,
TLS or live Azure responses. Deployment and custom-domain setup are separate.
