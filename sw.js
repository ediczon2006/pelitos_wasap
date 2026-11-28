/* ==========================================================================
   Pelitos App — Service Worker PWA (v2.2.0)
   - Habilita instalación como App (Android, iOS, Windows, macOS)
   - Caché App Shell con soporte offline para la web pública y catálogos PDF
   - Seguridad estricta: NUNCA intercepta ni cachea /admin/*, /webhook ni /panel/*
   ========================================================================== */

const CACHE_NAME = "pelitos-app-shell-v2.2.0";
const CATALOG_CACHE = "pelitos-catalogs-v2.2.0";

const APP_SHELL_RELATIVE = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./paginas/styles.css",
  "./paginas/home.css",
  "./paginas/paginas.js",
  "./paginas/home.js",
  "./paginas/about.html",
  "./paginas/servicios.html",
  "./paginas/casos.html",
  "./paginas/contacto.html",
  "./public/logo.png",
  "./public/icon-192.png",
  "./public/icon-512.png",
  "./public/apple-touch-icon.png"
];

function resolveScopedUrls(relPaths) {
  const base = self.registration ? self.registration.scope : self.location.href;
  return relPaths.map((rel) => new URL(rel, base).toString());
}

function isSensitiveOrDynamicPath(pathname) {
  return (
    pathname.includes("/admin/") ||
    pathname.endsWith("/admin") ||
    pathname.includes("/webhook") ||
    pathname.includes("/panel/") ||
    pathname.endsWith("/panel") ||
    pathname.endsWith("/health")
  );
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) =>
        Promise.allSettled(
          resolveScopedUrls(APP_SHELL_RELATIVE).map((url) =>
            cache.add(new Request(url, { cache: "reload" }))
          )
        )
      )
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  const allowed = new Set([CACHE_NAME, CATALOG_CACHE]);
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.map((key) => (allowed.has(key) ? Promise.resolve() : caches.delete(key)))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (isSensitiveOrDynamicPath(url.pathname)) return;

  // Catálogos PDF: Cache-first bajo demanda (para lectura offline tras abrirlos)
  if (url.pathname.endsWith(".pdf")) {
    event.respondWith(
      caches.open(CATALOG_CACHE).then(async (cache) => {
        const cached = await cache.match(req);
        if (cached) return cached;
        const fresh = await fetch(req);
        if (fresh && fresh.ok) {
          cache.put(req, fresh.clone());
        }
        return fresh;
      })
    );
    return;
  }

  // Navegaciones HTML: Network-first con respaldo offline al App Shell
  if (req.mode === "navigate" || (req.headers.get("accept") || "").includes("text/html")) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(async () => {
          const cached = await caches.match(req, { ignoreSearch: true });
          if (cached) return cached;
          const fallbackUrl = new URL("./index.html", self.registration.scope).toString();
          return caches.match(fallbackUrl);
        })
    );
    return;
  }

  // Assets estáticos (CSS, JS, iconos, manifest): Stale-While-Revalidate
  event.respondWith(
    caches.open(CACHE_NAME).then(async (cache) => {
      const cached = await cache.match(req, { ignoreSearch: true });
      const networkPromise = fetch(req)
        .then((res) => {
          if (res && res.ok) {
            cache.put(req, res.clone());
          }
          return res;
        })
        .catch(() => null);

      return cached || networkPromise;
    })
  );
});
