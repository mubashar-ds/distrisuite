import { demonstration, kindOf, publicSite } from "./application.mjs";
import { report, reportHeaders } from "./report.mjs";

const publicHost = new URL(publicSite).hostname;

export default {
  async fetch(request, env) {
    const { method } = request;
    const url = new URL(request.url);
    function refuse(status, body, headers) {
      return new Response(method === "HEAD" ? null : body, {
        status,
        headers: { ...reportHeaders, ...headers },
      });
    }

    const secure = url.protocol === "https:";
    if (url.hostname !== publicHost || (secure && url.origin !== publicSite)) {
      return refuse(421, "Misdirected Request");
    }
    const isReport = url.pathname === "/index.html";
    const methods = isReport ? ["GET", "HEAD"] : kindOf(url.pathname)?.methods;
    if (!methods) return refuse(404, "Not Found");
    if (!methods.includes(method)) {
      return refuse(405, "Method Not Allowed", { Allow: methods.join(", ") });
    }
    if (!secure) {
      // A page can be asked for again. A visitor's data should never have been sent this way.
      return methods.includes("HEAD")
        ? refuse(308, null, { Location: publicSite + url.pathname })
        : refuse(403, "HTTPS Required");
    }
    return isReport ? report(request) : demonstration(request, url, env);
  },
};
