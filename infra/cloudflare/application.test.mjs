import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import { publicPaths } from "./application.mjs";
import worker from "./worker.mjs";

const site = "https://distrisuite.mubashar.tech";
const azure = "https://distrisuite-demo.victorioussmoke-c55e3228.uaenorth.azurecontainerapps.io";
const PROXY_KEY = "k".repeat(64);
const token = "A-_9".repeat(10) + "abc";
const cookie = "__Host-distri=" + token;
const issued = cookie + "; HttpOnly; Max-Age=7200; Path=/; SameSite=strict; Secure";
const run = "0123456789abcdef0123456789abcdef";
const api = "/api/v1/businesses/6f1c8f54-8c1c-4a55-9d0a-0f7a3f1f2b11";
const types = { page: "text/html", example: "text/html", script: "text/javascript", style: "text/css",
  drawing: "image/svg+xml", picture: "image/png" };

function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });
}
function upstream(t, answer) {
  const mock = t.mock.method(globalThis, "fetch", async (...args) => answer(new Request(...args), ...args));
  t.mock.method(console, "warn", () => {});
  return { get count() { return mock.mock.callCount(); }, sent: (i = 0) => new Request(...mock.mock.calls[i].arguments),
    options: (i = 0) => mock.mock.calls[i].arguments[1] };
}
function ask(path, { env = { PROXY_KEY }, ...options } = {}) {
  return worker.fetch(new Request(site + path, options), env);
}
function post(path, body = {}, headers = {}, options = {}) {
  return ask(path, { method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
    headers: { Origin: site, "Content-Type": "application/json", Cookie: cookie, ...headers }, ...options });
}
const posting = { "X-Workspace": run, "Idempotency-Key": "key-1" };

test("every public file is listed, so a new one cannot be forgotten or guessed", () => {
  const listed = [...publicPaths.keys()].filter((path) => /\.(mjs|css|svg)$/.test(path)).sort();
  const present = ["hosted", "operations"].flatMap((folder) =>
    readdirSync(new URL(`../../web/${folder}/`, import.meta.url)).filter((name) => /\.(mjs|css|svg)$/.test(name)),
  );
  assert.deepEqual(listed, present.map((name) => "/" + name).sort());
});

test("pages and assets are fetched from the fixed application without visitor headers", async (t) => {
  const calls = upstream(t, (request) => {
    const kind = publicPaths.get(new URL(request.url).pathname);
    return new Response("content", { headers: { "Content-Type": types[kind] + "; charset=utf-8",
      "Set-Cookie": issued, Server: "envoy", Location: azure, "X-Internal": "1" } });
  });
  let i = 0;
  for (const [path, kind] of publicPaths) {
    if (!types[kind]) continue;
    const response = await ask(path + "?utm=1", { headers: { Cookie: cookie, Authorization: "Bearer x",
      "CF-Connecting-IP": "192.0.2.1", "X-Forwarded-For": "1.2.3.4", "User-Agent": "test" } });
    assert.equal(response.status, 200, path);
    assert.equal(await response.text(), "content");
    const sent = calls.sent(i);
    assert.equal(sent.url, azure + path);
    assert.deepEqual([...sent.headers].filter(([name]) => !["cache-control", "pragma"].includes(name)), []);
    assert.deepEqual([calls.options(i).redirect, calls.options(i).cache], ["manual", "no-store"]);
    for (const name of ["set-cookie", "server", "location", "x-internal"]) assert.equal(response.headers.get(name), null);
    const policy = response.headers.get("content-security-policy");
    assert.match(policy, path === "/example" ? /^default-src 'none'; style-src 'unsafe-inline'/ : /^default-src 'self'/);
    assert.match(policy, /frame-ancestors 'none'/);
    assert.equal(response.headers.get("strict-transport-security"), "max-age=31536000");
    assert.equal(response.headers.get("x-content-type-options"), "nosniff");
    i += 1;
  }
  const head = await ask("/", { method: "HEAD" });
  assert.deepEqual([head.status, head.body, calls.sent(i).method], [200, null, "HEAD"]);
});

test("a start carries only the session, the translated origin and the attested address", async (t) => {
  const calls = upstream(t, () => json({ state: "preparing", run }, 202, { "Set-Cookie": issued, "X-Request-Id": "abc" }));
  const response = await post("/visitor/session", { mode: "guided" }, {
    Cookie: `_ga=1; ${cookie}; __cf_bm=2`, Authorization: "Bearer x", "X-Forwarded-For": "1.2.3.4",
    "X-Distri-Client": "203.0.113.9", "X-Distri-Proxy-Key": "forged", "CF-Connecting-IP": "192.0.2.1", "X-Workspace": run,
  });
  assert.equal(response.status, 202);
  assert.equal(response.headers.get("set-cookie"), issued);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.equal(response.headers.get("x-request-id"), "abc");
  const headers = Object.fromEntries(calls.sent().headers);
  delete headers["cache-control"];
  delete headers.pragma;
  assert.deepEqual(headers, { "content-type": "application/json", cookie, origin: azure,
    "x-distri-client": "192.0.2.1", "x-distri-proxy-key": PROXY_KEY });
  assert.equal(await calls.sent().text(), '{"mode":"guided"}');
});

test("the proxy key travels only on a start, and is optional", async (t) => {
  const calls = upstream(t, () => json({ state: "none" }));
  await ask("/visitor/session", { headers: { "X-Distri-Client": "9.9.9.9" } });
  await post("/visitor/end", { workspace: run });
  await post(api + "/sales", {}, posting);
  await post("/visitor/session", { mode: "guided" }, {}, { env: {} });
  for (let i = 0; i < 4; i += 1) {
    const names = [...calls.sent(i).headers.keys()];
    assert.ok(!names.some((name) => name.startsWith("x-distri")), String(i));
  }
});

test("a posting keeps its body, query, workspace and retry identity", async (t) => {
  const calls = upstream(t, () => json({ ok: true }, 201, { "Set-Cookie": issued }));
  const response = await post(api + "/sales?after=a%2Fb", { sale_ref: "S-1" }, posting);
  assert.equal(response.status, 201);
  assert.deepEqual(await response.json(), { ok: true });
  assert.equal(response.headers.get("set-cookie"), null, "Only a start may set the session");
  const sent = calls.sent();
  assert.equal(sent.url, azure + api + "/sales?after=a%2Fb");
  assert.equal(await sent.text(), '{"sale_ref":"S-1"}');
  assert.equal(sent.headers.get("x-workspace"), run);
  assert.equal(sent.headers.get("idempotency-key"), "key-1");
  assert.equal(sent.headers.get("cookie"), cookie);
});

test("repeated workspace names stay visibly repeated", async (t) => {
  const calls = upstream(t, () => json({ error: { code: "WORKSPACE_CHANGED" } }, 401));
  const headers = new Headers({ Origin: site, Cookie: cookie });
  headers.append("X-Workspace", run);
  headers.append("X-Workspace", run);
  const response = await ask(api + "/overview", { headers });
  assert.equal(response.status, 401);
  assert.equal((await response.json()).error.code, "WORKSPACE_CHANGED");
  assert.equal(calls.sent().headers.get("x-workspace"), `${run}, ${run}`);
});

test("ambiguous or malformed session cookies are not forwarded", async (t) => {
  const calls = upstream(t, () => json({ state: "none" }));
  const cookies = [`${cookie}; ${cookie}`, "__Host-distri=short", "distri=" + token, "x__Host-distri=" + token, cookie + "x"];
  for (const [i, value] of cookies.entries()) {
    await ask("/visitor/session", { headers: { Cookie: value } });
    assert.equal(calls.sent(i).headers.get("cookie"), null, value);
  }
});

test("foreign, missing and lookalike origins are refused before Azure", async (t) => {
  const calls = upstream(t, () => json({}));
  for (const path of ["/visitor/session", "/visitor/end", api + "/sales"]) {
    for (const origin of [undefined, "null", "https://example.org", azure, "https://mubashar.tech", site + ".example.org",
      site + "/", "http://distrisuite.mubashar.tech", `${site}, ${site}`]) {
      const headers = { "Content-Type": "application/json", Cookie: cookie, ...(origin && { Origin: origin }) };
      const response = await ask(path, { method: "POST", body: "{}", headers });
      assert.equal(response.status, 403, `${path} ${origin}`);
      assert.equal(response.headers.get("access-control-allow-origin"), null);
    }
  }
  for (const headers of [{ Origin: "https://example.org" }, { "Sec-Fetch-Site": "cross-site" }, { "Sec-Fetch-Site": "same-site" }])
    assert.equal((await ask("/visitor/session", { headers })).status, 403);
  assert.equal(calls.count, 0);
  for (const place of ["same-origin", "none"])
    assert.equal((await ask("/visitor/session", { headers: { "Sec-Fetch-Site": place } })).status, 200);
});

test("a link from another site can still open a page", async (t) => {
  upstream(t, () => new Response("page", { headers: { "Content-Type": "text/html" } }));
  assert.equal((await ask("/", { headers: { "Sec-Fetch-Site": "cross-site" } })).status, 200);
});

test("unlisted paths and methods never reach Azure", async (t) => {
  const calls = upstream(t, () => json({}));
  for (const path of ["/demo/", "/example/", "/health/live", "/health/ready", "/session", "/docs", "/openapi.json", "/favicon.ico",
    "/hosted/gateway.py", "/api/v1/businesses/", "/api/v1/businesses/other/sales", api, api + "/", api + "//sales",
    api + "/../../../../health/live", "/visitor/session/", "/DEMO", "/%64emo", "//example.org/demo"])
    assert.equal((await ask(path)).status, 404, path);
  for (const [path, method, allow] of [["/", "POST", "GET, HEAD"], ["/app.mjs", "DELETE", "GET, HEAD"], ["/visitor/session", "PUT", "GET, POST"],
    ["/visitor/end", "GET", "POST"], [api + "/sales", "OPTIONS", "GET, POST"], [api + "/sales", "DELETE", "GET, POST"]]) {
    const response = await ask(path, { method });
    assert.deepEqual([response.status, response.headers.get("allow")], [405, allow], path);
  }
  assert.equal(calls.count, 0);
});

test("oversized, non-JSON and overlong requests stop at the Worker", async (t) => {
  const calls = upstream(t, () => json({}, 201));
  const code = async (response) => [response.status, (await response.json()).error.code];
  assert.deepEqual(await code(await post("/visitor/session", "x".repeat(1025))), [413, "BODY_TOO_LARGE"]);
  assert.deepEqual(await code(await post(api + "/sales", "x".repeat(128 * 1024 + 1), posting)), [413, "BODY_TOO_LARGE"]);
  const stream = new ReadableStream({ start(c) { for (let i = 0; i < 129; i += 1) c.enqueue(new Uint8Array(1024)); c.close(); } });
  assert.deepEqual(await code(await ask(api + "/sales", { method: "POST", body: stream, duplex: "half",
    headers: { Origin: site, "Content-Type": "application/json" } })), [413, "BODY_TOO_LARGE"]);
  assert.deepEqual(await code(await post(api + "/sales", "{}", { "Content-Type": "text/plain" })), [415, "JSON_REQUIRED"]);
  assert.deepEqual(await code(await ask(api + "/sales?after=" + "x".repeat(2048))), [414, "QUERY_TOO_LONG"]);
  assert.equal(calls.count, 0);
  assert.equal((await post(api + "/sales", "x".repeat(128 * 1024), posting)).status, 201);
});

test("a stalled upload ends without reaching Azure", async (t) => {
  const calls = upstream(t, () => json({}));
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const pending = ask(api + "/sales", { method: "POST", body: new ReadableStream(), duplex: "half",
    headers: { Origin: site, "Content-Type": "application/json" } });
  await new Promise(setImmediate);
  t.mock.timers.tick(15000);
  const response = await pending;
  assert.deepEqual([response.status, (await response.json()).error.code], [408, "REQUEST_TIMEOUT"]);
  assert.equal(calls.count, 0);
});

test("application refusals keep their status, code and waiting time", async (t) => {
  for (const [status, code, wait] of [[503, "CAPACITY_REACHED", "60"], [429, "TOO_MANY_STARTS", "400"], [409, "WORKSPACE_ACTIVE", null],
    [401, "SESSION_ENDED", null], [502, "RESULT_UNCONFIRMED", null]]) {
    const calls = upstream(t, () => json({ error: { code } }, status, wait ? { "Retry-After": wait } : {}));
    const response = await post("/visitor/session", { mode: "guided" });
    assert.deepEqual([response.status, (await response.json()).error.code, response.headers.get("retry-after")], [status, code, wait]);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(calls.count, 1);
    t.mock.restoreAll();
  }
});

test("redirects, platform pages, wrong types and failures are private", async (t) => {
  const secret = "azurecontainerapps.io envoy internal";
  const html = { "Content-Type": "text/html" };
  const answers = [
    () => new Response(null, { status: 307, headers: { Location: azure + "/demo" } }),
    () => new Response(secret, { status: 404, headers: html }),
    () => new Response(secret, { status: 503, headers: { "Content-Type": "text/plain" } }),
    () => new Response(secret, { headers: { "Content-Type": "application/octet-stream" } }),
    () => new Response("x", { headers: { ...html, "Content-Length": "99999999" } }),
    () => new Response(new Uint8Array(2 * 1024 * 1024 + 1), { headers: html }),
    () => { throw new TypeError(secret); },
  ];
  for (const [i, answer] of answers.entries()) {
    const calls = upstream(t, answer);
    const check = async (response, status, code) => {
      const text = await response.text();
      assert.equal(response.status, status, String(i));
      assert.doesNotMatch(text + JSON.stringify([...response.headers]), /azure|envoy|internal/i);
      assert.equal(response.headers.get("location"), null);
      assert.equal(response.headers.get("cache-control"), "no-store");
      if (code) assert.equal(JSON.parse(text).error.code, code);
      else assert.match(text, /href="\/index\.html"/);
    };
    await check(await ask("/"), 503);
    await check(await ask("/demo"), 503);
    await check(await ask("/example"), 503);
    await check(await ask("/app.mjs"), 502, "UNAVAILABLE");
    await check(await ask("/visitor/session"), 502, "UNAVAILABLE");
    await check(await ask(api + "/overview"), 502, "UNAVAILABLE");
    // The outcome is unknown, so the browser keeps the entry for a retry.
    await check(await post(api + "/sales", {}, posting), 502, "RESULT_UNCONFIRMED");
    assert.equal(calls.count, 7, "The Worker never repeats a request itself");
    t.mock.restoreAll();
  }
});

test("a weakened or repeated session cookie is refused", async (t) => {
  for (const cookies of [
    [issued.replace("; HttpOnly", "")], [issued.replace("; Secure", "")], [issued.replace("strict", "none")],
    [issued + "; Domain=mubashar.tech"], [issued.replace("Path=/", "Path=/demo")], ["__Host-distri=x; HttpOnly; Path=/; SameSite=strict; Secure"],
    [issued, issued],
  ]) {
    upstream(t, () => {
      const response = json({}, 202);
      for (const value of cookies) response.headers.append("Set-Cookie", value);
      return response;
    });
    const response = await post("/visitor/session", { mode: "guided" });
    assert.deepEqual([response.status, response.headers.get("set-cookie")], [502, null], cookies.join());
    t.mock.restoreAll();
  }
  upstream(t, () => json({}, 202, { "Set-Cookie": "acaAffinity=1; Path=/" }));
  const response = await post("/visitor/session", { mode: "guided" });
  assert.deepEqual([response.status, response.headers.get("set-cookie")], [202, null]);
});

for (const stage of ["headers", "body"]) {
  test("allows a cold start sixty seconds for " + stage, async (t) => {
    let signal;
    upstream(t, (_, url, options) => {
      signal = options.signal;
      return stage === "headers" ? new Promise(() => {}) : new Response(new ReadableStream(), { headers: { "Content-Type": "text/html" } });
    });
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const pending = ask("/");
    await new Promise(setImmediate);
    t.mock.timers.tick(59_999);
    await new Promise(setImmediate);
    assert.equal(signal.aborted, false);
    t.mock.timers.tick(1);
    const response = await pending;
    assert.deepEqual([response.status, response.headers.get("retry-after"), signal.aborted], [503, "30", true]);
  });
}

test("failure logs identify no visitor", async (t) => {
  upstream(t, () => { throw new Error(cookie); });
  const warn = t.mock.method(console, "warn", () => {});
  await post(api + "/sales", { sale_ref: "PRIVATE" }, { ...posting, "CF-Connecting-IP": "192.0.2.1" });
  const [line] = warn.mock.calls[0].arguments;
  assert.deepEqual(JSON.parse(line), { event: "application_unavailable", expected: "application/json", error: "Error" });
});

test("Worker, gateway and template agree on the proxy header and setting names", () => {
  const read = (path) => readFileSync(new URL("../../" + path, import.meta.url), "utf8");
  for (const name of ["X-Distri-Proxy-Key", "X-Distri-Client"]) {
    assert.ok(read("infra/cloudflare/application.mjs").includes(name));
    assert.ok(read("hosted/gateway.py").includes(name.toLowerCase()));
  }
  assert.ok(read("infra/container-app.bicep").includes("DISTRI_DEMO_PROXY_KEY"));
});
