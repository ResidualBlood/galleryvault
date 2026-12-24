"use strict";

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;
  if (request.mode !== "navigate" && request.destination !== "document") return;

  event.respondWith(
    (async () => {
      const cached = await caches.match("/index.html", { ignoreSearch: true });
      return cached ?? fetch(request);
    })(),
  );
});
