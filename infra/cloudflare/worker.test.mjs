import assert from "node:assert/strict";
import test from "node:test";
import worker from "./worker.mjs";

const site = "https://distrisuite.mubashar.tech";
const origin = "https://distridemoxlyym7rfg3qmg.z1.web.core.windows.net/index.html";
const html = "<style>body { color: teal }</style><h1>Receiving reconciliation</h1>";
const limit = 256 * 1024;

function request(path, method = "GET") {
  return worker.fetch(new Request(site + path, { method }));
}

test("GET serves only the fixed HTML and strips visitor and upstream headers", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    new Response(html, {
      headers: {
        "Content-Type": "Text/HTML; charset=utf-8",
        "Set-Cookie": "origin=example",
        "X-Origin": "private",
      },
    }),
  );
  const visitor = new Request(site + "/index.html?next=https://example.org", {
    headers: {
      Cookie: "demo=1",
      Authorization: "Bearer example",
      "X-Visitor": "example",
    },
  });
  const response = await worker.fetch(visitor);
  assert.equal(fetch.mock.callCount(), 1);
  const sent = new Request(...fetch.mock.calls[0].arguments);
  assert.equal(sent.url, origin);
  assert.equal(sent.method, "GET");
  assert.equal(sent.redirect, "manual");
  assert.equal(sent.credentials, "omit");
  assert.deepEqual([...sent.headers], []);
  assert.equal(response.status, 200);
  assert.equal(await response.text(), html);
  const headers = response.headers;
  assert.equal(headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(headers.get("set-cookie"), null);
  assert.equal(headers.get("x-origin"), null);
  assert.equal(headers.get("strict-transport-security"), "max-age=31536000");
  assert.equal(headers.get("x-content-type-options"), "nosniff");
  assert.equal(headers.get("x-frame-options"), "DENY");
  assert.equal(headers.get("referrer-policy"), "no-referrer");
  assert.equal(headers.get("permissions-policy"), "camera=(), microphone=(), geolocation=()");
  assert.equal(
    headers.get("content-security-policy"),
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  );
});

test("HEAD checks the same document without returning a body", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    new Response(null, { headers: { "Content-Type": "text/html" } }),
  );
  const response = await request("/index.html?ignored", "HEAD");
  const sent = new Request(...fetch.mock.calls[0].arguments);
  assert.equal(sent.url, origin);
  assert.equal(sent.method, "HEAD");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(response.body, null);
});

test("accepts exactly 256 KiB without changing the bytes", async (t) => {
  const bytes = new Uint8Array(limit).fill(65);
  bytes[limit - 1] = 66;
  const headers = { "Content-Type": "text/html", "Content-Length": String(limit) };
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(bytes.subarray(0, -1));
      controller.enqueue(bytes.subarray(-1));
      controller.close();
    },
  });
  t.mock.method(globalThis, "fetch", async () => new Response(body, { headers }));
  const response = await request("/index.html");
  assert.equal(response.status, 200);
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
});

test("rejects an oversized Content-Length before reading, including on HEAD", async (t) => {
  const headers = { "Content-Type": "text/html", "Content-Length": String(limit + 1) };
  const pull = t.mock.fn((controller) => controller.close());
  const cancel = t.mock.fn();
  const body = new ReadableStream({ pull, cancel }, { highWaterMark: 0 });
  t.mock.method(globalThis, "fetch", async (_, { method }) =>
    new Response(method === "HEAD" ? null : body, { headers }),
  );
  const response = await request("/index.html");
  assert.equal(response.status, 502);
  assert.equal(await response.text(), "Bad Gateway");
  assert.equal(pull.mock.callCount(), 0);
  assert.equal(cancel.mock.callCount(), 1);
  const head = await request("/index.html", "HEAD");
  assert.equal(head.status, 502);
  assert.equal(head.body, null);
});

for (const length of [null, "12"]) {
  const label = length === null ? "missing" : "understated";
  test("cancels at byte 262145 with " + label + " Content-Length", async (t) => {
    const headers = new Headers({ "Content-Type": "text/html" });
    if (length !== null) headers.set("Content-Length", length);
    const cancel = t.mock.fn();
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(new Uint8Array(limit));
        controller.enqueue(new Uint8Array(1));
      },
      pull(controller) {
        controller.close();
      },
      cancel,
    }, { highWaterMark: 0 });
    t.mock.method(globalThis, "fetch", async () => new Response(body, { headers }));
    const response = await request("/index.html");
    assert.equal(response.status, 502);
    assert.equal(await response.text(), "Bad Gateway");
    assert.equal(cancel.mock.callCount(), 1);
  });
}

test("HTTP redirects use the fixed hostname and omit the query", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => null);
  for (const [path, method] of [["/", "HEAD"], ["/index.html", "GET"]]) {
    const visitor = new Request("http://distrisuite.mubashar.tech:8080" + path + "?x=1", { method });
    const response = await worker.fetch(visitor);
    assert.equal(response.status, 308);
    assert.equal(response.headers.get("location"), site + path);
    assert.equal(response.body, null);
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("other hosts, ports and insecure visitor requests never reach Azure", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => null);
  for (const [url, status] of [
    ["https://example.org/", 421],
    ["http://example.org/index.html", 421],
    ["https://distrisuite.mubashar.tech:8443/", 421],
    ["https://www.distrisuite.mubashar.tech/", 421],
    ["http://distrisuite.mubashar.tech/visitor/session", 403],
  ]) {
    const response = await worker.fetch(new Request(url));
    assert.equal(response.status, status, url);
    assert.equal(response.headers.get("location"), null);
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("unknown paths and unsupported methods never reach Azure", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => null);
  for (const path of ["/other", "/index.html/", "//example.org", "/%2Findex.html"]) {
    assert.equal((await request(path)).status, 404);
  }
  const missing = await request("/missing", "HEAD");
  assert.equal(missing.status, 404);
  assert.equal(missing.body, null);
  for (const method of ["POST", "PUT", "DELETE", "OPTIONS"]) {
    const response = await request("/index.html", method);
    assert.equal(response.status, 405);
    assert.equal(response.headers.get("allow"), "GET, HEAD");
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("redirects, error pages, partial responses and non-HTML fail closed", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => null);
  for (const [status, type] of [
    [302, "text/html"],
    [404, "text/html"],
    [500, "text/html"],
    [206, "text/html"],
    [200, "application/json"],
    [200, "text/htmlx"],
    [200, null],
  ]) {
    fetch.mock.mockImplementationOnce(async () => {
      const headers = new Headers({ Location: "https://example.org/" });
      if (type) headers.set("Content-Type", type);
      return new Response(new Uint8Array([1]), { status, headers });
    });
    const response = await request("/index.html");
    assert.equal(response.status, 502);
    assert.equal(response.headers.get("location"), null);
    assert.equal(await response.text(), "Bad Gateway");
  }
});

test("network errors are private, including on HEAD", async (t) => {
  t.mock.method(globalThis, "fetch", async () => {
    throw new Error("internal detail");
  });
  const response = await request("/index.html");
  assert.equal(response.status, 502);
  assert.equal(await response.text(), "Bad Gateway");
  const head = await request("/index.html", "HEAD");
  assert.equal(head.status, 502);
  assert.equal(head.body, null);
});

for (const stage of ["headers", "body"]) {
  test("aborts after five seconds waiting for " + stage, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const fetch = t.mock.method(globalThis, "fetch", async () => {
      if (stage === "headers") return new Promise(() => {});
      return new Response(new ReadableStream(), { headers: { "Content-Type": "text/html" } });
    });
    const pending = request("/index.html");
    await new Promise(setImmediate);
    const sent = new Request(...fetch.mock.calls[0].arguments);
    t.mock.timers.tick(4999);
    await new Promise(setImmediate);
    assert.equal(sent.signal.aborted, false);
    t.mock.timers.tick(1);
    const response = await pending;
    assert.equal(response.status, 502);
    assert.equal(sent.signal.aborted, true);
  });
}
