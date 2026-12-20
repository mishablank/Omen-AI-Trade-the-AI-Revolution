// OMEN Worker.
//
// Static assets (HTML, images, favicon) are served straight from ./omen by the
// [assets] binding. The *data* files, however, must never be the copy that
// was bundled at deploy time — they'd go stale between deploys. For those paths
// (listed under assets.run_worker_first in wrangler.jsonc) this Worker runs first
// and streams the object live from the R2 bucket the GitHub Action writes to, so
// the dashboard is always current with no redeploy.
//
// On an R2 miss (e.g. before the first Action upload) it falls back to the bundled
// asset via env.ASSETS, so the site never hard-breaks during bootstrap.

// The dashboard's views. These are not separate assets — they are the same document, so
// this set is the only place a route is declared. "today" is included so a guessed or
// bookmarked /polymarket-ai-index/today renders the Today view (the client reads it back
// from the path) instead of a bare 404; the in-app nav still links Today to the base path.
const DASHBOARD_VIEWS = new Set([
  "today",
  "markets",
  "gpu",
  "prediction-markets",
  "methodology",
]);

const CORE_FILES = new Set(["market-data.json","history.json","snapshots.csv"]);
const DATA_FILES = {
  "/summary.json": { key: "summary.json", type: "application/json" },
  "/history.json": { key: "history.json", type: "application/json" },
  "/feeds.json": { key: "feeds.json", type: "application/json" },
  "/market-data.json": { key: "market-data.json", type: "application/json" },
  "/snapshots.csv":    { key: "snapshots.csv",    type: "text/csv" },
  "/capex-data.json":  { key: "capex-data.json",  type: "application/json" },
  "/china-data.json":  { key: "china-data.json",  type: "application/json" },
  "/china-metrics.csv": { key: "china-metrics.csv", type: "text/csv" },
};

// Edge-cache briefly: data refreshes on the order of tens of minutes, so ~60s keeps
// R2 read volume tiny while the dashboard still reads as live.
const CACHE_CONTROL = "public, max-age=0, s-maxage=60, must-revalidate";

// Security headers on everything this Worker hands out. The pages render remote API
// data through innerHTML behind esc()/safeUrl (omen-common.js); the CSP is the
// backstop for the one call site that misses them. It cannot stop inline-script
// injection — the pages ARE inline scripts, so script-src needs 'unsafe-inline' —
// but it does block external script loads, plugin content, framing, form posts and
// any exfil fetch to a host that is not one of the five APIs the pages actually use.
//
// Network access is confined to published first-party datasets.
const CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline'",   // every page is one inline script
  "style-src 'self' 'unsafe-inline'",    // inline style attributes throughout
  "img-src 'self' data:",
  "connect-src 'self'",
  "font-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

// Wrap a response with the security headers. CSP and the legacy frame header only
// make sense on documents, so they key off content-type; nosniff, referrer policy
// and HSTS go on everything, data files and 304s included. The copy via the
// Response constructor is required — asset responses arrive immutable.
function secured(resp) {
  const r = new Response(resp.body, resp);
  r.headers.set("x-content-type-options", "nosniff");
  r.headers.set("referrer-policy", "strict-origin-when-cross-origin");
  r.headers.set("strict-transport-security", "max-age=31536000");
  if ((r.headers.get("content-type") || "").includes("text/html")) {
    r.headers.set("content-security-policy", CSP);
    r.headers.set("x-frame-options", "DENY");
  }
  return r;
}

export default {
  async scheduled(event, env) {
    const scheduled = new Date(event.scheduledTime).toISOString();
    if (event.cron === "*/15 * * * *") {
      if (!env.OMEN_DISPATCH_TOKEN) {
        console.warn("Configure OMEN_DISPATCH_TOKEN to enable the 15 minute clock");
        return;
      }
      const response = await fetch("https://api.github.com/repos/mishablank/Omen-AI-Trade-the-AI-Revolution/actions/workflows/core.yml/dispatches", {
        method: "POST",
        headers: {Authorization: "Bearer " + env.OMEN_DISPATCH_TOKEN,
          "User-Agent":"omen-clock", "Content-Type":"application/json"},
        body: JSON.stringify({ref:"main",inputs:{scheduled}})
      });
      if (!response.ok) throw Error("Core dispatch failed: " + response.status);
      return;
    }
    let at;
    try {
      const item = await env.DATA.get("summary.json");
      at = item && (await item.json()).at;
    } catch (error) { console.error("Unable to read heartbeat", error); }
    const limitMinutes = env.OMEN_DISPATCH_TOKEN ? 45 : 90;
    if (at && Math.abs(event.scheduledTime - Date.parse(at)) <= limitMinutes * 60000) return;
    const message = "OMEN missed its " + limitMinutes + "-minute refresh window. Last publication " + (at || "unavailable");
    console.error(message);
    if (env.NTFY_TOPIC) {
      const last = await env.DATA.get("watchdog-alert").catch(()=>null);
      if (last?.uploaded && event.scheduledTime - last.uploaded.getTime() < 3600000) return;
      const response = await fetch("https://ntfy.sh/" + encodeURIComponent(env.NTFY_TOPIC),
        {method:"POST",body:message});
      if (!response.ok) throw Error("Heartbeat alert failed");
      await env.DATA.put("watchdog-alert", scheduled);
    } else throw Error(message);
  },

  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    // The dashboard is one document with five views (Today + four deep dives). Serve the
    // same asset for every /polymarket-ai-index/<view> path and let the page read
    // location.pathname to pick the view: one fetch of the data, instant view switching,
    // and real shareable URLs. Unknown subpaths fall through to the normal 404.
    const view = url.pathname.match(/^\/polymarket-ai-index\/([a-z-]+)\/?$/);
    if (view && DASHBOARD_VIEWS.has(view[1])) {
      const asset = new URL("/polymarket-ai-index", url.origin);
      return secured(await env.ASSETS.fetch(new Request(asset, request)));
    }

    const edition = /^\/editions\/\d{8}T\d{6}Z\.json$/.test(url.pathname);
    const spec = edition ? {key:url.pathname.slice(1), type:"application/json"} : DATA_FILES[url.pathname];

    if (spec && env.DATA) {
      try {
        let key = spec.key;
        if (CORE_FILES.has(key)) {
          const pointer = await env.DATA.get("summary.json");
          const slot = pointer && (await pointer.json()).slot;
          if (slot === "a" || slot === "b") key = "core/" + slot + "/" + key;
        }
        const obj = await env.DATA.get(key);
        if (obj) {
          const headers = new Headers();
          obj.writeHttpMetadata(headers); // carries any stored content-type/etag
          headers.set("content-type", `${spec.type}; charset=utf-8`);
          headers.set("cache-control", edition ? "public, max-age=31536000, immutable" : CACHE_CONTROL);
          if (obj.httpEtag) headers.set("etag", obj.httpEtag);
          headers.set("x-omen-source", "r2");
          // honour conditional requests so the edge/browser can 304
          const inm = request.headers.get("if-none-match");
          if (inm && obj.httpEtag && inm === obj.httpEtag) {
            return secured(new Response(null, { status: 304, headers }));
          }
          return secured(new Response(obj.body, { headers }));
        }
      } catch (e) {
        // fall through to the bundled asset on any R2 error
      }
    }

    // everything else — and any R2 miss/error — is served from the bundled assets
    const fallback = secured(await env.ASSETS.fetch(request));
    if (spec) fallback.headers.set("x-omen-source","bundle");
    return fallback;
  },
};
