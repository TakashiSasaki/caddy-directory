"use strict";
// Never cache status or DNS data, previews or cross-origin sites.
const PREFIX = "caddy-directory-shell-";
const CACHE = PREFIX + "__ASSET_REVISION__";
const ASSETS = [
  "__JAIL_ASSETS__",
  "/", "/proxies/", "/overview.css", "/overview.js", "/directory.css", "/directory.js", "/dns.js", "/install.js",
  "/manifest.webmanifest", "/favicon.svg", "/favicon.ico", "/icons/favicon-32.png",
  "/icons/app-192.png", "/icons/app-512.png", "/icons/apple-touch-icon.png",
  "/icons/maskable.svg", "/icons/maskable-512.png"
];
self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(ASSETS.map(path => new Request(path, {cache:"reload",credentials:"omit"})));
    await self.skipWaiting();
  })());
});
self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    const keys=await caches.keys();
    await Promise.all(keys.filter(k=>k.startsWith(PREFIX)&&k!==CACHE).map(k=>caches.delete(k)));
    await self.clients.claim();
  })());
});
self.addEventListener("fetch", event => {
  const request=event.request;
  if(request.method!=="GET"||request.headers.has("Authorization")||request.headers.has("Range"))return;
  const url=new URL(request.url);
  if(url.pathname==="/index.html")url.pathname="/";
  if(url.pathname==="/proxies"||url.pathname==="/proxies/index.html")url.pathname="/proxies/";
  if(url.pathname==="/fail2ban"||url.pathname==="/fail2ban/index.html")url.pathname="/fail2ban/";
  if(url.origin!==self.location.origin||url.search||!ASSETS.includes(url.pathname))return;
  event.respondWith((async () => {
    try {
      // HTTP error pages carry the live notice. The cache is for network loss.
      const response = await fetch(request);
      // Keep only the most recent public directory for offline reading.
      if (url.pathname==="/proxies/" && response.ok && !response.redirected &&
          response.headers.get("Content-Type")?.startsWith("text/html") &&
          response.headers.get("X-Directory-Page")==="public") {
        try { await (await caches.open(CACHE)).put("/proxies/", response.clone()); } catch {}
      }
      return response;
    } catch {
      const cached=await caches.open(CACHE);
      const fallback=await cached.match(url.pathname);
      if (!fallback) return Response.error();
      if (!["/", "/proxies/", "/fail2ban/"].includes(url.pathname)) return fallback;
      // navigator.onLine can stay true while all network requests are failing.
      // Annotate only a navigation served from the offline fallback.
      const headers = new Headers(fallback.headers);
      for (const name of ["content-encoding","content-length","etag","last-modified"]) headers.delete(name);
      const markup = (await fallback.text()).replace('<html lang="ja">','<html lang="ja" data-offline-shell>');
      return new Response(markup,{headers});
    }
  })());
});
