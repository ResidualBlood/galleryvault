import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import FavListView from "../FavListView.vue";
import {
  fetchFavoriteCategories,
  fetchFavoriteItems,
  type FavoriteItem,
} from "@/api/favorites";
import { fetchSettings } from "@/api/settings";
import { resetAppSettingsCache } from "@/composables/useAppSettings";
import { i18n } from "@/i18n";

vi.mock("@/api/favorites", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/favorites")>();
  return {
    ...actual,
    fetchFavoriteCategories: vi.fn(),
    fetchFavoriteItems: vi.fn(),
  };
});

vi.mock("@/api/settings", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/settings")>();
  return {
    ...actual,
    fetchSettings: vi.fn(),
  };
});

const Stub = { template: "<div />" };

const LOCAL_FAV: FavoriteItem = {
  favcat: 0,
  gid: 5001,
  token: "tok5001",
  title: "Local Favorite",
  title_jpn: null,
  url: "https://e-hentai.org/g/5001/tok5001/",
  gallery_id: 42,
  category: "manga",
  page_count: 24,
  cover_url: "/covers/42.jpg",
  file_size: 2048,
  note: null,
  first_seen_at: "2025-10-01T10:00:00Z",
  is_local: true,
  tags: [],
};

const CLOUD_FAV: FavoriteItem = {
  favcat: 0,
  gid: 5002,
  token: "tok5002",
  title: "Cloud Favorite",
  title_jpn: null,
  url: "https://e-hentai.org/g/5002/tok5002/",
  gallery_id: null,
  category: "doujinshi",
  page_count: 18,
  cover_url: "/covers/5002.jpg",
  file_size: 1024,
  note: null,
  first_seen_at: "2025-10-02T10:00:00Z",
  is_local: false,
  tags: [],
};

async function mountFavList(
  items: FavoriteItem[] = [LOCAL_FAV, CLOUD_FAV],
  settings: Record<string, unknown> = {
    favorites_cloud_open: "app",
    exhentai_cookie_configured: true,
  },
  path = "/favorites/0",
) {
  resetAppSettingsCache();
  vi.mocked(fetchFavoriteCategories).mockResolvedValue([{ favcat: 0, name: "Default" }]);
  vi.mocked(fetchFavoriteItems).mockResolvedValue({
    total: items.length,
    page: 1,
    page_size: 24,
    state: "all",
    items,
  });
  vi.mocked(fetchSettings).mockResolvedValue(settings);

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/favorites", name: "favorites", component: Stub },
      { path: "/favorites/:id", name: "favorites-list", component: FavListView },
      { path: "/gallery/:id", name: "gallery", component: Stub },
      { path: "/reader/:id/:page", name: "reader", component: Stub },
      { path: "/online/g/:gid/:token", name: "online-detail", component: Stub },
      { path: "/online/g/:gid/:token/read/:page", name: "online-reader", component: Stub },
    ],
  });
  await router.push(path);
  await router.isReady();

  const wrapper = mount(FavListView, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, i18n] },
  });
  await flushPromises();
  return { wrapper, router };
}

describe("FavListView link targets and modifier clicks", () => {
  beforeEach(() => {
    localStorage.clear();
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("points local card detail and quick-read links to local gallery_id instead of EH gid", async () => {
    const { wrapper } = await mountFavList();
    const localCard = wrapper.get('[data-testid="gallery-card"][data-id="5001"]');
    expect(localCard.get(".gallery-card__link").attributes("href")).toBe("/gallery/42");
    expect(localCard.get('[data-testid="card-quick-read"]').attributes("href")).toBe("/reader/42/0");
    wrapper.unmount();
  });

  it("points cloud card links to online routes in app mode and external URL in external mode", async () => {
    const { wrapper } = await mountFavList();
    const cloudCard = wrapper.get('[data-testid="gallery-card"][data-id="5002"]');
    expect(cloudCard.get(".gallery-card__link").attributes("href")).toBe("/online/g/5002/tok5002");
    expect(cloudCard.get('[data-testid="card-quick-read"]').attributes("href")).toBe(
      "/online/g/5002/tok5002/read/0",
    );
    wrapper.unmount();

    const ext = await mountFavList([CLOUD_FAV], {
      favorites_cloud_open: "external",
      exhentai_cookie_configured: true,
    });
    const extCard = ext.wrapper.get('[data-testid="gallery-card"][data-id="5002"]');
    const extLink = extCard.get(".gallery-card__link");
    expect(extLink.attributes("href")).toBe("https://e-hentai.org/g/5002/tok5002/");
    expect(extLink.attributes("target")).toBe("_blank");
    expect(extCard.find('[data-testid="card-quick-read"]').exists()).toBe(false);
    ext.wrapper.unmount();
  });

  it("does not preventDefault on Ctrl / Meta / Shift modified clicks", async () => {
    const { wrapper, router } = await mountFavList();
    const pushSpy = vi.spyOn(router, "push");
    const link = wrapper.get('[data-testid="gallery-card"][data-id="5001"] .gallery-card__link')
      .element as HTMLAnchorElement;

    for (const init of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }]) {
      const event = new MouseEvent("click", {
        bubbles: true,
        cancelable: true,
        button: 0,
        ...init,
      });
      link.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(false);
    }
    expect(pushSpy).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("uses local gallery_id and online routes in table view rows too", async () => {
    localStorage.setItem("gv_view_mode", JSON.stringify({ favlist: "table" }));
    const { wrapper } = await mountFavList();
    const localRow = wrapper.get('[data-testid="gallery-table-row"][data-id="5001"]');
    const cloudRow = wrapper.get('[data-testid="gallery-table-row"][data-id="5002"]');
    expect(localRow.get(".gallery-table-row__link").attributes("href")).toBe("/gallery/42");
    expect(cloudRow.get(".gallery-table-row__link").attributes("href")).toBe(
      "/online/g/5002/tok5002",
    );
    wrapper.unmount();
  });
});
