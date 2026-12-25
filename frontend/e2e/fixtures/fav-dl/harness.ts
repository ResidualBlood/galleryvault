import { createApp, h } from "vue";
import { createPinia } from "pinia";
import { RouterView, createRouter, createWebHashHistory } from "vue-router";
import FavoritesView from "@/views/favorites/FavoritesView.vue";
import FavListView from "@/views/favorites/FavListView.vue";
import DownloadsView from "@/views/downloads/DownloadsView.vue";
import HistoryView from "@/views/history/local/HistoryView.vue";
import Toast from "@/components/ui/Toast.vue";
import { i18n, setLocale } from "@/i18n";
import "@/styles/tokens.css";
import "@/styles/base.css";

const params = new URLSearchParams(location.search);
const view = params.get("view") ?? "favorites";
const storedTheme = (() => {
  try {
    return localStorage.getItem("gv_theme");
  } catch {
    return null;
  }
})();
const theme =
  storedTheme === "light" || storedTheme === "dark"
    ? storedTheme
    : params.get("theme") === "light"
      ? "light"
      : "dark";
const defaultPath: Record<string, string> = {
  favorites: "/favorites",
  favlist: "/favorites/1",
  downloads: "/downloads",
  history: "/history",
};
const target = params.get("path") ?? defaultPath[view] ?? "/favorites";

document.documentElement.dataset.theme = theme;
setLocale("zh");

const Stub = {
  render: () => h("div", { class: "harness-stub", "data-testid": "stub-route" }),
};

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/favorites", name: "favorites", component: FavoritesView },
    { path: "/favorites/:id", name: "favorites-list", component: FavListView },
    { path: "/downloads", name: "downloads", component: DownloadsView },
    { path: "/history", name: "history", component: HistoryView },
    { path: "/library", name: "library", component: Stub },
    { path: "/updates", name: "updates", component: Stub },
    { path: "/gallery/:id", name: "gallery", component: Stub },
    { path: "/reader/:id/:page", name: "reader", component: Stub },
    { path: "/online/g/:gid/:token", name: "online-detail", component: Stub },
    { path: "/online/g/:gid/:token/read/:page?", name: "online-reader", component: Stub },
    { path: "/:pathMatch(.*)*", component: Stub },
  ],
});

await router.push(target);
await router.isReady();

const app = createApp({
  render: () =>
    h("div", { class: "harness", "data-testid": "harness" }, [h(RouterView), h(Toast)]),
});

app.use(createPinia());
app.use(i18n);
app.use(router);
app.mount("#app");
