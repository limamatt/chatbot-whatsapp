// Service worker do painel: recebe notificações push e abre a conversa ao tocar.
// v2: páginas sempre buscadas no servidor (nunca a cópia guardada pelo navegador).
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  await self.clients.claim();
  // Apaga qualquer cópia guardada e recarrega as abas abertas com a versão antiga.
  for (const k of await caches.keys()) await caches.delete(k);
  for (const c of await self.clients.matchAll({ type: "window" })) {
    try { await c.navigate(c.url); } catch (_) {}
  }
})()));

self.addEventListener("push", (event) => {
  let data = { title: "Novo atendimento", body: "", url: "/painel" };
  try { data = { ...data, ...event.data.json() }; } catch (_) {}
  event.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body,
      icon: "/icon-192.png",
      badge: "/icon-192.png",
      tag: data.url,          // agrupa avisos da mesma conversa
      renotify: true,
      silent: false,
      requireInteraction: true,                 // no PC, fica na tela até alguém clicar
      vibrate: [400, 150, 400, 150, 400, 150, 600], // Android: vibração longa e insistente
      data: { url: data.url },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = event.notification.data?.url || "/painel";
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if (new URL(c.url).pathname === "/painel") { await c.focus(); return c.navigate(url); }
    }
    return self.clients.openWindow(url);
  })());
});

// Abrir uma página (painel, simulador) sempre pega a versão mais nova do servidor.
// Também é necessário para o navegador oferecer "Instalar app". Sem modo offline.
self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request, { cache: "no-store" }).catch(() => fetch(event.request)));
  }
});
