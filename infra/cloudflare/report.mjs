// The original INV-104 report, served from Azure Storage without the application.
import { readLimited, within } from "./bounded.mjs";

const origin = "https://distridemoxlyym7rfg3qmg.z1.web.core.windows.net/index.html";
const maxHtmlBytes = 256 * 1024;
export const reportHeaders = {
  "Content-Security-Policy":
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  "Strict-Transport-Security": "max-age=31536000",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};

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
  return method === "HEAD" ? null : readLimited(upstream.body, maxHtmlBytes, signal);
}

export async function report({ method }) {
  try {
    const body = await within(5000, (signal) => loadDashboard(method, signal));
    return new Response(body, {
      headers: { ...reportHeaders, "Content-Type": "text/html; charset=utf-8" },
    });
  } catch {
    return new Response(method === "HEAD" ? null : "Bad Gateway", {
      status: 502,
      headers: reportHeaders,
    });
  }
}
