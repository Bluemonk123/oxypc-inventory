/* Inventory Lifecycle app — minimal service worker (2026-12-09, Pankaj; v2).
 * Makes the web app installable on phones (no Play Store). Deliberately NO
 * caching: stock, prices and stages must always be live. Served from /sw.js so
 * its scope is the whole app (the Trade Partner and Telecalling apps keep their
 * own, narrower workers).
 *
 * When a page can't be fetched (phone just woke up, network not ready yet), it
 * retries once, then shows a "Loading…" screen in the login-page style with the
 * green loader bar. That screen keeps retrying and opens the page as soon as
 * the connection is back; only if the phone is really offline does it say so. */
const WAIT_HTML = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0f1923">
<title>Inventory Lifecycle</title>
<style>
html,body{height:100%;margin:0}
body{background:#0f1923;color:#e8f0fa;font-family:Inter,"Segoe UI",Arial,sans-serif;display:flex;align-items:center;justify-content:center;overflow:hidden;position:relative}
.bg{position:fixed;inset:0;background:radial-gradient(circle at 20% 30%,rgba(3,119,194,.18),transparent 45%),radial-gradient(circle at 80% 75%,rgba(14,58,122,.25),transparent 50%)}
.bg:before{content:"";position:absolute;inset:-60px;background-image:linear-gradient(rgba(3,119,194,.07) 1px,transparent 1px),linear-gradient(90deg,rgba(3,119,194,.07) 1px,transparent 1px);background-size:60px 60px;animation:g 40s linear infinite}
@keyframes g{to{transform:translate(60px,60px)}}
.c{position:relative;text-align:center;width:min(280px,80vw)}
.logo{width:92px;height:92px;border-radius:50%;background:#0f1923;display:inline-flex;align-items:center;justify-content:center;box-shadow:0 0 0 6px rgba(3,119,194,.18)}
.logo svg{width:64px;height:64px}
h1{font-size:20px;font-weight:700;margin:16px 0 18px;color:#fff}
.bar{height:4px;background:rgba(232,245,238,.15);border-radius:2px;overflow:hidden}
.bar span{display:block;height:100%;width:35%;border-radius:2px;background:linear-gradient(90deg,#16a34a,#22c55e,#16a34a);animation:b 1.1s ease-in-out infinite}
@keyframes b{0%{transform:translateX(-110%)}100%{transform:translateX(310%)}}
p{font-size:13.5px;color:#9fb3c8;margin:14px 0 0;min-height:1.4em}
@media (prefers-reduced-motion:reduce){.bar span{animation:none;width:100%}.bg:before{animation:none}}
</style></head><body><div class="bg"></div><div class="c">
<span class="logo"><svg width="64" height="64" xmlns="http://www.w3.org/2000/svg" viewBox="7 7 50 50">
<!-- OxyPC box logo, C2 Round, no tile, full detail. Dark version: green box, white symbols. For dark backgrounds (Dark #212529, Navy, near-black). -->
<defs><clipPath id="oxyBoxdark0"><path d="M28.06 11.17Q32 9 35.94 11.17L48.06 17.83Q52 20 52 24.50L52 39.50Q52 44 48.06 46.17L35.94 52.83Q32 55 28.06 52.83L15.94 46.17Q12 44 12 39.50L12 24.50Q12 20 15.94 17.83Z"/></clipPath></defs>
<g clip-path="url(#oxyBoxdark0)">
<path d="M32 9l20 11v24L32 55 12 44V20z" fill="#129042"/>
<path d="M12 20l20 11 20-11L32 9z" fill="#54BA48"/>
<path d="M32 31v24l20-11V20z" fill="#0B6B30"/>
<g transform="matrix(1 .55 0 1 0 0)"><g transform="translate(22 24) scale(.85) translate(-22 -24)"><rect x="15.5" y="18" width="13" height="9" rx="1" fill="none" stroke="#ffffff" stroke-width="2.2"/><path d="M14 30h16" stroke="#ffffff" stroke-width="2.6" stroke-linecap="round"/></g></g>
<g transform="matrix(20 -11 0 24 32 31)"><g transform="translate(0.07 0.008) scale(0.92)"><path d="M.30 .24h.36q.04 0 .04 .04v.10h.10l.10 .14v.20q0 .03-.03 .03H.30q-.03 0-.03-.03V.27q0-.03 .03-.03z" fill="#ffffff"/><path d="M.73 .42h.06l.07 .10h-.13z" fill="#0B6B30"/><circle cx=".40" cy=".70" r=".12" fill="#0B6B30"/><circle cx=".40" cy=".70" r=".085" fill="#ffffff"/><circle cx=".79" cy=".70" r=".12" fill="#0B6B30"/><circle cx=".79" cy=".70" r=".085" fill="#ffffff"/><path d="M.14 .36h.12M.06 .48h.20" stroke="#ffffff" stroke-width=".055" stroke-linecap="round"/></g></g>
<path d="M25 21.4L29.5 23.88L39 18.65" fill="none" stroke="#0B6B30" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M25 20L29.5 22.48L39 17.25" fill="none" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
</g>
</svg></span>
<h1>Inventory Lifecycle</h1><div class="bar"><span></span></div><p id="m">Loading…</p></div>
<script>
(function(){var n=0,m=document.getElementById('m');
function tick(){n++;
 if(!navigator.onLine&&n>2){m.textContent="You're offline — it will open when you're back online.";}
 else if(n>8){m.textContent='Still connecting…';}
 fetch(location.href,{cache:'no-store',credentials:'same-origin',redirect:'manual'})
  .then(function(){location.reload();})
  .catch(function(){setTimeout(tick,1500);});}
setTimeout(tick,600);window.addEventListener('online',function(){location.reload();});})();
</script></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

self.addEventListener("fetch", (event) => {
  if (event.request.mode !== "navigate") return;
  if (event.request.method !== "GET") return;   // never retry or replace a form submit
  event.respondWith((async () => {
    try {
      return await fetch(event.request);
    } catch (e) {
      // one quick retry: the first request after the phone wakes often fails
      try { await sleep(700); return await fetch(event.request); } catch (e2) {}
      return new Response(WAIT_HTML, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
    }
  })());
});
