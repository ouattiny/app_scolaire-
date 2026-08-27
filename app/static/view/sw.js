/*
  Service worker de l'application mobile VIEW.

  Règle centrale : ce fichier ne met JAMAIS en cache ni n'intercepte les
  requêtes vers /api/ — la base de données du serveur reste la seule
  source qui fait foi (section 1 du cahier des charges). Il se contente
  de mettre en cache la coquille (HTML/CSS/JS/icônes) pour que l'appli
  s'ouvre instantanément et reste installable même sans réseau ; la
  gestion des écritures hors-ligne (notes, pointage) est faite plus haut,
  dans app.js, via une file d'attente locale — jamais ici.
*/
const VERSION_CACHE = "view-coquille-v1";
const RESSOURCES_COQUILLE = [
  "/view/",
  "/static/view/app.css",
  "/static/view/app.js",
  "/static/view/icons/icon-192.png",
  "/static/view/icons/icon-512.png",
];

self.addEventListener("install", (evenement) => {
  evenement.waitUntil(
    caches.open(VERSION_CACHE)
      .then((cache) => cache.addAll(RESSOURCES_COQUILLE))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (evenement) => {
  evenement.waitUntil(
    caches.keys()
      .then((cles) => Promise.all(cles.filter((c) => c !== VERSION_CACHE).map((c) => caches.delete(c))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (evenement) => {
  const url = new URL(evenement.request.url);

  if (url.pathname.startsWith("/api/")) return; // jamais intercepté — voir note en tête de fichier
  if (evenement.request.method !== "GET") return;

  evenement.respondWith(
    fetch(evenement.request)
      .then((reponse) => {
        const copie = reponse.clone();
        caches.open(VERSION_CACHE).then((cache) => cache.put(evenement.request, copie));
        return reponse;
      })
      .catch(() => caches.match(evenement.request).then((trouve) => trouve || caches.match("/view/")))
  );
});
