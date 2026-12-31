// Forwards an explicit list of requests to the hosted demonstration.
// Requests and responses are rebuilt from allowed parts. Nothing else crosses.
import { readLimited, within } from "./bounded.mjs";
import { reportHeaders } from "./report.mjs";

export const publicSite = "https://distrisuite.mubashar.tech";
const application = "https://distrisuite-demo.victorioussmoke-c55e3228.uaenorth.azurecontainerapps.io";

// Covers a cold start. The application's own limit for a business request is shorter.
const responseMs = 60_000;
const uploadMs = 15_000;
const maxResponseBytes = 2 * 1024 * 1024;
const maxCommandBytes = 1024;
const maxDocumentBytes = 128 * 1024;
const maxQueryLength = 2048;

const applicationHeaders = {
  ...reportHeaders,
  "Content-Security-Policy":
    "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  "Cross-Origin-Resource-Policy": "same-origin",
};
const cookieName = "__Host-distri";
const cookiePair = /^__Host-distri=[\w-]{43}$/;
const business = /^\/api\/v1\/businesses\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\/[^/].{0,511}$/;

const kinds = {
  page: { methods: ["GET", "HEAD"], type: "text/html", cache: "no-cache, no-transform" },
  // The report has inline styles and no scripts, so it keeps the stricter policy.
  example: { methods: ["GET", "HEAD"], type: "text/html", cache: "no-cache, no-transform", policy: reportHeaders },
  script: { methods: ["GET", "HEAD"], type: "text/javascript", cache: "public, max-age=300" },
  style: { methods: ["GET", "HEAD"], type: "text/css", cache: "public, max-age=300" },
  drawing: { methods: ["GET", "HEAD"], type: "image/svg+xml", cache: "public, max-age=300" },
  picture: { methods: ["GET", "HEAD"], type: "image/png", cache: "public, max-age=300" },
  session: { methods: ["GET", "POST"], type: "application/json", cache: "no-store", limit: maxCommandBytes },
  ending: { methods: ["POST"], type: "application/json", cache: "no-store", limit: maxCommandBytes },
  business: { methods: ["GET", "POST"], type: "application/json", cache: "no-store", limit: maxDocumentBytes },
};
export const publicPaths = new Map([
  ["/", "page"],
  ["/demo", "page"],
  ["/example", "example"],
  ...["api", "app", "demo", "format", "forms", "landing", "state", "tour", "ui", "views", "visitor"].map(
    (name) => [`/${name}.mjs`, "script"],
  ),
  ...["app", "demo", "site"].map((name) => [`/${name}.css`, "style"]),
  ["/mark.svg", "drawing"],
  ["/images/hosted-supplier.png", "picture"],
  ["/visitor/session", "session"],
  ["/visitor/end", "ending"],
]);

export function kindOf(pathname) {
  return kinds[publicPaths.get(pathname) ?? (business.test(pathname) ? "business" : undefined)];
}

function reply(request, kind, status, body, headers) {
  return new Response(request.method === "HEAD" ? null : body, {
    status,
    headers: { ...(kind.policy ?? applicationHeaders), "Cache-Control": "no-store", ...headers },
  });
}

function problem(request, kind, status, code) {
  const error = { code, request_id: crypto.randomUUID().replaceAll("-", "") };
  return reply(request, kind, status, JSON.stringify({ error }), {
    "Content-Type": "application/json",
  });
}

const starting = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>DistriSuite is starting</title></head>
<body><h1>The demonstration is not ready yet</h1>
<p>It rests when nobody is using it and can take a moment to start. Please try again shortly.</p>
<p><a href="/">Try again</a></p><p><a href="/index.html">Read the INV-104 sample report</a>, which is served separately.</p></body></html>`;

// What a visitor sees when the application gives no usable answer.
function unavailable(request, kind) {
  if (kind.type === "text/html") {
    return reply(request, kind, 503, starting, {
      "Content-Type": "text/html; charset=utf-8",
      "Retry-After": "30",
    });
  }
  // A posting may have been committed, so the browser must keep it for a retry.
  const unsure = kind === kinds.business && request.method === "POST";
  return problem(request, kind, 502, unsure ? "RESULT_UNCONFIRMED" : "UNAVAILABLE");
}

function fromThisSite(request, kind) {
  const origin = request.headers.get("Origin");
  if (request.method === "POST") return origin === publicSite;
  if (origin !== null && origin !== publicSite) return false;
  const context = request.headers.get("Sec-Fetch-Site");
  return !kind.limit || context === null || ["same-origin", "none"].includes(context);
}

function requestHeaders(request, kind, env) {
  const headers = new Headers();
  if (!kind.limit) return headers;
  // Analytics, Cloudflare and other cookies stay here.
  const cookies = (request.headers.get("Cookie") ?? "")
    .split(";")
    .map((pair) => pair.trim())
    .filter((pair) => pair.startsWith(cookieName + "="));
  if (cookies.length === 1 && cookiePair.test(cookies[0])) headers.set("Cookie", cookies[0]);
  // Repeated values arrive joined by a comma, which the application refuses.
  for (const name of kind === kinds.business ? ["X-Workspace", "Idempotency-Key"] : []) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  if (request.method === "POST") {
    headers.set("Content-Type", "application/json");
    // The browser's own origin has been checked against publicSite. This names the hop to Azure.
    headers.set("Origin", application);
  }
  if (kind === kinds.session && request.method === "POST" && env?.PROXY_KEY) {
    // Cloudflare supplies CF-Connecting-IP. The key lets the application tell this value from a forged one.
    headers.set("X-Distri-Proxy-Key", env.PROXY_KEY);
    headers.set("X-Distri-Client", request.headers.get("CF-Connecting-IP") ?? "");
  }
  return headers;
}

function sessionCookie(upstream) {
  const [cookie, ...others] = upstream.headers
    .getSetCookie()
    .filter((value) => value.startsWith(cookieName + "="));
  if (!cookie) return null;
  const [pair, ...attributes] = cookie.split(";").map((part) => part.trim());
  const flags = attributes.map((part) => part.toLowerCase()).sort();
  const age = flags.findIndex((flag) => /^max-age=\d{1,5}$/.test(flag));
  if (age >= 0) flags.splice(age, 1);
  if (others.length || !cookiePair.test(pair) || flags.join() !== "httponly,path=/,samesite=strict,secure") {
    throw new Error("Unexpected session cookie");
  }
  return cookie;
}

async function forward(request, kind, url, body, headers, signal) {
  const query = kind === kinds.business ? url.search : "";
  const upstream = await fetch(application + url.pathname + query, {
    method: request.method,
    headers,
    body,
    signal,
    redirect: "manual",
    cache: "no-store",
  });
  const type = (upstream.headers.get("Content-Type") ?? "").split(";")[0].trim().toLowerCase();
  const { status } = upstream;
  // Azure answers with its own pages while the application is stopped or starting.
  // Requiring the expected type keeps those private and never treats one as a result.
  const usable = status === 200 || (kind.limit && ([201, 202].includes(status) || status >= 400));
  if (!usable || type !== kind.type || Number(upstream.headers.get("Content-Length")) > maxResponseBytes) {
    await upstream.body?.cancel();
    throw new Error("Unexpected application response");
  }
  const kept = {
    "Content-Type": type.startsWith("text/") ? type + "; charset=utf-8" : type,
    "Cache-Control": kind.cache,
  };
  const id = upstream.headers.get("X-Request-Id") ?? "";
  if (/^[\w-]{1,64}$/.test(id)) kept["X-Request-Id"] = id;
  const wait = upstream.headers.get("Retry-After") ?? "";
  if (/^\d{1,5}$/.test(wait)) kept["Retry-After"] = wait;
  if (kind === kinds.session && request.method === "POST") {
    const cookie = sessionCookie(upstream);
    if (cookie) kept["Set-Cookie"] = cookie;
  }
  const content = request.method === "HEAD" ? null : await readLimited(upstream.body, maxResponseBytes, signal);
  return reply(request, kind, status, content, kept);
}

export async function demonstration(request, url, env) {
  const kind = kindOf(url.pathname);
  if (!fromThisSite(request, kind)) return problem(request, kind, 403, "FORBIDDEN");
  if (url.search.length > maxQueryLength) return problem(request, kind, 414, "QUERY_TOO_LONG");
  let body;
  if (request.method === "POST") {
    if (!/^application\/json(?:\s*;[^,]*)?$/i.test(request.headers.get("Content-Type") ?? "")) {
      return problem(request, kind, 415, "JSON_REQUIRED");
    }
    try {
      if (Number(request.headers.get("Content-Length")) > kind.limit) throw new RangeError("Too large");
      body = await within(uploadMs, (signal) => readLimited(request.body, kind.limit, signal));
    } catch (error) {
      // Nothing has been forwarded, so the browser can safely discard this entry.
      return error instanceof RangeError
        ? problem(request, kind, 413, "BODY_TOO_LARGE")
        : problem(request, kind, 408, "REQUEST_TIMEOUT");
    }
  }
  try {
    const headers = requestHeaders(request, kind, env);
    return await within(responseMs, (signal) => forward(request, kind, url, body, headers, signal));
  } catch (error) {
    // No address, path, cookie or identifier. `wrangler tail` shows it.
    console.warn(JSON.stringify({ event: "application_unavailable", expected: kind.type, error: error.name }));
    return unavailable(request, kind);
  }
}
