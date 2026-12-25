const publicSite = "https://distrisuite.mubashar.tech";
const origin = "https://distridemoxlyym7rfg3qmg.z1.web.core.windows.net/index.html";
const maxHtmlBytes = 256 * 1024;
const securityHeaders = {
  "Content-Security-Policy":
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  "Strict-Transport-Security": "max-age=31536000",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};

async function readHtml(body) {
  const bytes = new Uint8Array(maxHtmlBytes);
  const reader = body.getReader();
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return bytes.subarray(0, size);
      if (size + value.byteLength > maxHtmlBytes) {
        await reader.cancel();
        throw new Error("Dashboard too large");
      }
      bytes.set(value, size);
      size += value.byteLength;
    }
  } finally {
    reader.releaseLock();
  }
}

async function loadDashboard(method, signal) {
  const upstream = await fetch(origin, {
    method,
    signal,
    redirect: "manual",
    credentials: "omit",
  });
  const type = upstream.headers.get("Content-Type") ?? "";
  const isHtml = /^text\/html(?:\s*;[^,]*)?$/i.test(type);
  if (upstream.status !== 200 || upstream.redirected || !isHtml) {
    throw new Error("Unexpected dashboard response");
  }
  if (Number(upstream.headers.get("Content-Length")) > maxHtmlBytes) {
    await upstream.body?.cancel();
    throw new Error("Dashboard too large");
  }
  return method === "HEAD" ? null : readHtml(upstream.body);
}

export default {
  async fetch(request) {
    const { method } = request;
    const { protocol, pathname } = new URL(request.url);
    function reply(status, body, headers) {
      return new Response(method === "HEAD" ? null : body, {
        status,
        headers: { ...securityHeaders, ...headers },
      });
    }

    if (pathname !== "/" && pathname !== "/index.html") return reply(404, "Not Found");
    if (method !== "GET" && method !== "HEAD") {
      return reply(405, "Method Not Allowed", { Allow: "GET, HEAD" });
    }
    if (protocol === "http:") {
      return reply(308, null, { Location: publicSite + pathname });
    }

    // Keep the deadline active until the entire small HTML document has arrived.
    const controller = new AbortController();
    let timer;
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("Origin timeout")), 5000);
    });
    try {
      const body = await Promise.race([loadDashboard(method, controller.signal), deadline]);
      return reply(200, body, { "Content-Type": "text/html; charset=utf-8" });
    } catch {
      controller.abort();
      return reply(502, "Bad Gateway");
    } finally {
      clearTimeout(timer);
    }
  },
};
