import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import SeriesView from "@/views/series/SeriesView.vue";
import SeriesDetailView from "@/views/series/SeriesDetailView.vue";
import TagsView from "@/views/tags/TagsView.vue";
import GalleryManageSection from "@/views/gallery/extra/GalleryManageSection.vue";
import {
  addSeriesItems,
  deleteSeries,
  fetchSeries,
  fetchSeriesDetail,
  fetchSeriesTombstones,
  renameSeries,
} from "@/api/series";
import { fetchTagFacets } from "@/api/library";
import { fetchGalleryLists, fetchLists } from "@/api/lists";
import { getGalleryFavorite } from "@/api/gallery";
import { fetchTags } from "@/api/tags";
import { ApiError } from "@/api/client";
import { i18n } from "@/i18n";
import { useSettingsStore } from "@/stores/settings";

vi.mock("@/api/series", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/series")>();
  return {
    ...actual,
    addSeriesItems: vi.fn(),
    fetchSeries: vi.fn(),
    fetchSeriesDetail: vi.fn(),
    fetchSeriesTombstones: vi.fn(),
    renameSeries: vi.fn(),
    deleteSeries: vi.fn(),
  };
});

vi.mock("@/api/lists", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/lists")>();
  return {
    ...actual,
    fetchLists: vi.fn(),
    fetchGalleryLists: vi.fn(),
  };
});

vi.mock("@/api/gallery", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/gallery")>();
  return {
    ...actual,
    getGalleryFavorite: vi.fn(),
  };
});

vi.mock("@/api/library", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/library")>();
  return {
    ...actual,
    fetchTagFacets: vi.fn(),
  };
});

vi.mock("@/api/tags", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/tags")>();
  return {
    ...actual,
    fetchTags: vi.fn(),
  };
});

const Stub = { template: "<div />" };

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/series", name: "series", component: SeriesView },
      { path: "/series/:id", name: "series-detail", component: SeriesDetailView },
      { path: "/tags", name: "tags", component: TagsView },
      { path: "/gallery/:id", name: "gallery", component: Stub },
      { path: "/reader/:id/:page", name: "reader", component: Stub },
      { path: "/library", name: "library", component: Stub },
      { path: "/online/g/:gid/:token", name: "online-detail", component: Stub },
    ],
  });
}

const API_ROOT = "/" + "api";

describe("SeriesView, SeriesDetailView and TagsView series tab", () => {
  beforeEach(() => {
    vi.mocked(fetchSeries).mockReset();
    vi.mocked(fetchSeriesDetail).mockReset();
    vi.mocked(fetchSeriesTombstones).mockReset();
    vi.mocked(renameSeries).mockReset();
    vi.mocked(deleteSeries).mockReset();
    vi.mocked(addSeriesItems).mockReset();
    vi.mocked(fetchLists).mockReset();
    vi.mocked(fetchGalleryLists).mockReset();
    vi.mocked(getGalleryFavorite).mockReset();
    vi.mocked(fetchTagFacets).mockReset();
    vi.mocked(fetchTags).mockReset();
    vi.mocked(fetchSeriesTombstones).mockResolvedValue([]);
    vi.mocked(fetchLists).mockResolvedValue([]);
    vi.mocked(fetchGalleryLists).mockResolvedValue([]);
    vi.mocked(getGalleryFavorite).mockResolvedValue({
      gid: null,
      token: null,
      favorite: false,
      favcats: [],
      favcat_names: [],
      note: null,
    });
  });

  it("renders series cards with single count badge, manual-only label, accessible names and URL sync", async () => {
    vi.mocked(fetchSeries).mockResolvedValue({
      items: [
        {
          id: 11,
          name: "Harbor Tales",
          match_key: "s::a::harbor",
          name_manual: false,
          author: "Maker North",
          count: 8,
          local_count: 6,
          cloud_count: 2,
          cover_url: `${API_ROOT}/galleries/1/thumb/0`,
        },
        {
          id: 12,
          name: "Manual Shelf",
          match_key: null,
          name_manual: true,
          count: 3,
          local_count: 3,
          cloud_count: 0,
          cover_url: null,
        },
      ],
      total: 2,
      page: 1,
      page_size: 24,
    });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(SeriesView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const cards = wrapper.findAll('[data-testid="series-card"]');
    expect(cards).toHaveLength(2);
    expect(cards[0].findAll('[data-testid="series-card-count"]')).toHaveLength(1);
    expect(cards[0].text().match(/8 本/g)?.length ?? 0).toBe(1);
    expect(cards[0].find('[data-testid="series-card-badge"]').exists()).toBe(false);
    expect(cards[1].find('[data-testid="series-card-badge"]').text()).toBe("手动");

    const cardLink = cards[0].get('[data-testid="series-card-link"]');
    expect(cardLink.attributes("href")).toBe("/series/11");
    expect(cardLink.attributes("aria-label")).toContain("Harbor Tales");
    expect(cardLink.attributes("aria-label")).toContain("8");
    expect(cards[0].get('[data-testid="series-card-author"]').text()).toBe("Maker North");
    expect(cardLink.attributes("aria-label")).toContain("Harbor Tales · Maker North");
    expect(cards[1].find('[data-testid="series-card-author"]').exists()).toBe(false);

    await wrapper.get('[data-testid="series-cat-other"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.query.category).toBe("other");

    await wrapper.get('[data-testid="series-sort"] select').setValue("count");
    await flushPromises();
    expect(router.currentRoute.value.query.sort).toBe("count");

    await wrapper.get('[data-testid="series-search-input"] input').setValue("Harbor");
    await wrapper.get("form[role='search']").trigger("submit");
    await flushPromises();
    expect(router.currentRoute.value.query.q).toBe("Harbor");
  });

  it("shows explicit not-found state with back link on missing series detail", async () => {
    vi.mocked(fetchSeriesDetail).mockRejectedValue(
      new ApiError("series not found", { status: 404 }),
    );

    const router = makeRouter();
    await router.push("/series/999");
    await router.isReady();

    const wrapper = mount(SeriesDetailView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(wrapper.find('[data-testid="series-not-found"]').exists()).toBe(true);
    await wrapper.get('[data-testid="series-not-found"] button').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("series");
  });

  it("shows series pill at end of TagsView without mixing into All tag count or opening tag menu", async () => {
    vi.mocked(fetchTagFacets).mockResolvedValue({
      total: 1,
      page: 1,
      page_size: 1,
      facets: [
        { namespace: "artist", total: 10 },
        { namespace: "female", total: 25 },
      ],
      items: [],
    });
    vi.mocked(fetchTags).mockResolvedValue({
      total: 1,
      page: 1,
      page_size: 100,
      facets: [],
      items: [{ namespace: "artist", name: "alpha", display: "Alpha", usage_count: 5 }],
    });
    vi.mocked(fetchSeries).mockResolvedValue({
      items: [
        { id: 30, name: "Big Anthology", count: 14, author: "Maker North" },
        { id: 31, name: "Small Story", count: 3, author: null },
      ],
      total: 2,
      page: 1,
      page_size: 100,
    });

    const router = makeRouter();
    await router.push("/tags");
    await router.isReady();

    const wrapper = mount(TagsView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const pills = wrapper.findAll('[data-testid^="tags-ns-"]');
    expect(pills.at(-1)?.attributes("data-testid")).toBe("tags-ns-series");
    expect(wrapper.get('[data-testid="tags-ns-all"]').text()).toContain("35");
    expect(wrapper.get('[data-testid="tags-ns-series"]').text()).toContain("2");

    await wrapper.get('[data-testid="tags-ns-series"]').trigger("click");
    await flushPromises();

    const seriesLinks = wrapper.findAll('[data-testid="tags-series-link"]');
    expect(seriesLinks).toHaveLength(2);
    expect(seriesLinks[0].attributes("href")).toBe("/series/30");
    expect(seriesLinks[0].attributes("aria-label")).toContain("Big Anthology");
    expect(seriesLinks[0].attributes("aria-label")).toContain("14");
    expect(seriesLinks.map((link) => link.text())).toEqual([
      "Big Anthology · Maker North",
      "Small Story",
    ]);

    await seriesLinks[0].trigger("contextmenu");
    await flushPromises();
    expect(wrapper.find('[data-testid="tag-menu"]').exists()).toBe(false);
  });

  it("uses server clamped page_size for totalPages when settings pageSize is 500 and shows ErrorState on non-404", async () => {
    const pinia = createPinia();
    const settings = useSettingsStore(pinia);
    settings.setPageSize(500);

    vi.mocked(fetchSeries).mockResolvedValue({
      items: [{ id: 1, name: "Item 1", count: 2 }],
      total: 450,
      page: 1,
      page_size: 200,
    });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const listWrapper = mount(SeriesView, {
      global: { plugins: [pinia, router, i18n] },
    });
    await flushPromises();
    expect(listWrapper.get('[data-testid="series-page-info"]').text()).toContain("1 / 3");
    listWrapper.unmount();

    vi.mocked(fetchSeriesDetail).mockRejectedValueOnce(
      new ApiError("validation failed", { status: 422 }),
    );
    await router.push("/series/11");
    const detailWrapper = mount(SeriesDetailView, {
      global: { plugins: [pinia, router, i18n] },
    });
    await flushPromises();
    expect(detailWrapper.find('[data-testid="series-not-found"]').exists()).toBe(false);
    expect(detailWrapper.find('[data-testid="error-state"]').exists()).toBe(true);
    detailWrapper.unmount();
  });

  it("replaces out-of-range page with last page on both series list and detail", async () => {
    vi.mocked(fetchSeries).mockImplementation(async (query) => {
      if ((query?.page ?? 1) > 2) {
        return { items: [], total: 40, page: query?.page ?? 3, page_size: 24 };
      }
      return {
        items: [{ id: 9, name: "Page Two Series", count: 2 }],
        total: 40,
        page: 2,
        page_size: 24,
      };
    });

    const router = makeRouter();
    await router.push("/series?page=3");
    await router.isReady();

    const listWrapper = mount(SeriesView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();
    expect(router.currentRoute.value.query.page).toBe("2");
    expect(listWrapper.find('[data-testid="series-empty"]').exists()).toBe(false);
    expect(listWrapper.findAll('[data-testid="series-card"]')).toHaveLength(1);
    listWrapper.unmount();

    vi.mocked(fetchSeriesDetail).mockImplementation(async (_id, query) => {
      if ((query?.page ?? 1) > 1) {
        return {
          id: 9,
          name: "Detail Clamp",
          count: 10,
          total: 10,
          page: query?.page ?? 2,
          page_size: 24,
          galleries: [],
        };
      }
      return {
        id: 9,
        name: "Detail Clamp",
        count: 10,
        total: 10,
        page: 1,
        page_size: 24,
        galleries: [
          {
            id: 101,
            gallery_id: 101,
            is_local: true,
            gid: 500101,
            token: "tok",
            title: "Member 1",
            category: "doujinshi",
            page_count: 12,
          },
        ],
      };
    });

    await router.push("/series/9?page=2");
    const detailWrapper = mount(SeriesDetailView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();
    expect(router.currentRoute.value.query.page).toBeUndefined();
    expect(detailWrapper.find('[data-testid="series-detail-empty"]').exists()).toBe(false);
    expect(detailWrapper.findAll('[data-testid="series-member"]')).toHaveLength(1);
    detailWrapper.unmount();
  });

  it("keeps loading active when switching from a paged series detail to another series", async () => {
    let resolveFirst!: (value: Awaited<ReturnType<typeof fetchSeriesDetail>>) => void;
    let resolveSecond!: (value: Awaited<ReturnType<typeof fetchSeriesDetail>>) => void;
    let calls = 0;

    vi.mocked(fetchSeriesDetail).mockImplementation((_id, _query, signal) => {
      calls += 1;
      if (calls === 1) {
        return new Promise((resolve, reject) => {
          resolveFirst = resolve;
          signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      }
      return new Promise((resolve) => {
        resolveSecond = resolve;
      });
    });

    const router = makeRouter();
    await router.push("/series/1?page=2");
    await router.isReady();

    const wrapper = mount(SeriesDetailView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    await router.push("/series/2");
    await flushPromises();

    expect(wrapper.find(".series-detail__skeletons").exists()).toBe(true);
    expect(wrapper.find('[data-testid="series-detail-empty"]').exists()).toBe(false);

    void resolveFirst;
    resolveSecond({
      id: 2,
      name: "Second Series",
      count: 1,
      total: 1,
      page: 1,
      page_size: 24,
      galleries: [],
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="series-detail-header"]').text()).toContain("Second Series");
    wrapper.unmount();
  });

  it("GalleryManageSection searches across 700 series, shows newest first, and always retains current series", async () => {
    const all700 = Array.from({ length: 700 }, (_, i) => ({
      id: i + 1,
      name: i === 699 ? "ZZZ Late Series 700" : i === 698 ? "Newly Created Series" : `Series ${String(i + 1).padStart(3, "0")}`,
      count: 2,
      updatedOrder: i === 698 ? 9999 : i,
    }));

    vi.mocked(fetchSeries).mockImplementation(async (query) => {
      const q = (query?.q ?? "").trim().toLowerCase();
      let filtered = all700.filter((item) => !q || item.name.toLowerCase().includes(q));
      if (query?.sort === "name") {
        filtered = [...filtered].sort((a, b) => a.name.localeCompare(b.name));
      } else {
        filtered = [...filtered].sort((a, b) => b.updatedOrder - a.updatedOrder);
      }
      const limit = query?.page_size ?? 50;
      return {
        items: filtered.slice(0, limit).map(({ id, name, count }) => ({ id, name, count })),
        total: filtered.length,
        page: 1,
        page_size: limit,
      };
    });
    vi.mocked(addSeriesItems).mockResolvedValue({ id: 700, added: 1 });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(GalleryManageSection, {
      props: {
        gallery: {
          id: 55,
          title: "Sample Gallery",
          page_count: 10,
          series: { id: 1, name: "Series 001" },
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const select = wrapper.get('[data-testid="gallery-series-select"] select');
    const initialOptionTexts = select.findAll("option").map((opt) => opt.text());
    expect(initialOptionTexts).toContain("Newly Created Series");
    expect(initialOptionTexts).toContain("Series 001");

    const searchInput = wrapper.get('[data-testid="gallery-series-search"] input');
    await searchInput.setValue("ZZZ Late");
    await searchInput.trigger("keydown.enter");
    await flushPromises();

    const searchedTexts = select.findAll("option").map((opt) => opt.text());
    expect(searchedTexts).toContain("ZZZ Late Series 700");
    expect(searchedTexts).toContain("Series 001");

    await select.setValue("700");
    await wrapper.get('[data-testid="gallery-add-to-series"]').trigger("click");
    await flushPromises();
    expect(addSeriesItems).toHaveBeenCalledWith(700, [55]);
    wrapper.unmount();
  });

  it("GalleryManageSection names the author only for series that share a name", async () => {
    vi.mocked(fetchSeries).mockResolvedValue({
      items: [
        { id: 1, name: "Tide", count: 2, author: "Maker North" },
        { id: 2, name: "Tide", count: 3, author: "Maker South" },
        { id: 3, name: "Reef", count: 2, author: null },
      ],
      total: 3,
      page: 1,
      page_size: 50,
    });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(GalleryManageSection, {
      props: { gallery: { id: 55, title: "Sample Gallery", page_count: 10 } },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const select = wrapper.get('[data-testid="gallery-series-select"] select');
    expect(select.findAll("option").map((option) => option.text())).toEqual([
      "Tide · Maker North",
      "Tide · Maker South",
      "Reef",
    ]);
    wrapper.unmount();
  });

  it("GalleryManageSection names the author of a current series that is not in the fetched page", async () => {
    vi.mocked(fetchSeries).mockResolvedValue({
      items: [{ id: 2, name: "Reef", count: 2, author: null }],
      total: 2,
      page: 1,
      page_size: 50,
    });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(GalleryManageSection, {
      props: {
        gallery: {
          id: 55,
          title: "Sample Gallery",
          page_count: 10,
          series: { id: 1, name: "Tide", author: "Maker North" },
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const select = wrapper.get('[data-testid="gallery-series-select"] select');
    expect(select.findAll("option").map((option) => option.text())).toEqual([
      "Tide · Maker North",
      "Reef",
    ]);
    wrapper.unmount();
  });

  it("GalleryManageSection keeps series search input mounted and focused without flashing seriesNone when clearing empty search", async () => {
    vi.mocked(fetchSeries).mockImplementation(async (query) => {
      const q = (query?.q ?? "").trim().toLowerCase();
      if (q) {
        return { items: [], total: 0, page: 1, page_size: 50 };
      }
      return {
        items: [{ id: 1, name: "Existing Series", count: 3 }],
        total: 1,
        page: 1,
        page_size: 50,
      };
    });

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(GalleryManageSection, {
      attachTo: document.body,
      props: {
        gallery: {
          id: 56,
          title: "Standalone Gallery",
          page_count: 10,
          series: null,
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const searchInput = wrapper.get('[data-testid="gallery-series-search"] input');
    const inputEl = searchInput.element as HTMLInputElement;
    inputEl.focus();
    expect(document.activeElement).toBe(inputEl);

    await searchInput.setValue("NoSuchSeries");
    await searchInput.trigger("keydown.enter");
    await flushPromises();
    expect(wrapper.find('[data-testid="gallery-series-select"]').exists()).toBe(false);
    expect(document.activeElement).toBe(inputEl);

    await searchInput.setValue("");
    expect(wrapper.find('[data-testid="gallery-series-search"] input').element).toBe(inputEl);
    expect(document.activeElement).toBe(inputEl);
    expect(wrapper.get('[data-testid="gallery-series"]').text()).not.toContain("还没有系列");

    wrapper.unmount();
  });

  it("GalleryManageSection shows only error when series fetch fails without empty-state hints", async () => {
    vi.mocked(fetchSeries).mockRejectedValue(new ApiError("series endpoint failed", { status: 500 }));

    const router = makeRouter();
    await router.push("/series");
    await router.isReady();

    const wrapper = mount(GalleryManageSection, {
      props: {
        gallery: {
          id: 57,
          title: "Error Gallery",
          page_count: 10,
          series: null,
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const card = wrapper.get('[data-testid="gallery-series"]');
    expect(card.text()).toContain("series endpoint failed");
    expect(card.text()).not.toContain("还没有系列");
    expect(card.text()).not.toContain("没有匹配的系列");

    const searchInput = wrapper.get('[data-testid="gallery-series-search"] input');
    await searchInput.setValue("Harbor");
    await searchInput.trigger("keydown.enter");
    await flushPromises();

    expect(card.text()).toContain("series endpoint failed");
    expect(card.text()).not.toContain("还没有系列");
    expect(card.text()).not.toContain("没有匹配的系列");

    wrapper.unmount();
  });
});
