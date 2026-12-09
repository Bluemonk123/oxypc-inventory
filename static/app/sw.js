/* Inventory Lifecycle app — minimal service worker (2026-12-09, Pankaj).
 * Makes the web app installable on phones (no Play Store) and shows a
 * friendly page when offline. Deliberately NO caching: stock, prices and
 * stages must always be live. Served from /sw.js so its scope is the whole app
 * (the Trade Partner and Telecalling apps keep their own, narrower workers). */
const OFFLINE_HTML = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Offline — Inventory Lifecycle</title>
<style>body{font-family:Inter,"Segoe UI",Arial,sans-serif;background:#f3f7f4;color:#1f2937;
display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;text-align:center;padding:24px}
.c{max-width:320px}img{width:72px;height:72px}h1{font-size:21px;margin:14px 0 8px;color:#129042}p{color:#4b5563;font-size:15px;line-height:1.5}
a.b{display:inline-block;text-decoration:none;margin-top:10px;background:#129042;color:#fff;border:0;border-radius:8px;padding:10px 18px;font-size:15px;font-weight:600}</style>
</head><body><div class="c"><img src="/static/app/icon-192.png" alt=""><h1>You're offline</h1>
<p>Inventory Lifecycle needs a connection — stock and stages are always live. Reconnect and try again.</p>
<a class="b" href="">Try again</a></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(event.request).catch(() =>
        new Response(OFFLINE_HTML, { headers: { "Content-Type": "text/html; charset=utf-8" } })
      )
    );
  }
});
