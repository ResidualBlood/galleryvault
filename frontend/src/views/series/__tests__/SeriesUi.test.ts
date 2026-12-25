import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import SeriesView from "@/views/series/SeriesView.vue";
import SeriesDetailView from "@/views/series/SeriesDetailView.vue";
import TagsView from "@/views/tags/TagsView.vue";
import {
  deleteSeries,
  fetchSeries,
  fetchSeriesDetail,
  fetchSeriesTombstones,
  renameSeries,
} from "@/api/series";
import { fetchTagFacets } from "@/api/library";
import { fetchTags } from "@/api/tags";
import { ApiError } from "@/api/client";
import { i18n } from "@/i18n";

vi.mock("@/api/series", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/series")>();
  return {
    ...actual,
    fetchSeries: vi.fn(),
    fetchSeriesDetail: vi.fn(),
    fetchSeriesTombstones: vi.fn(),
    renameSeries: vi.fn(),
    deleteSeries: vi.fn(),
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
    vi.mocked(fetchTagFacets).mockReset();
    vi.mocked(fetchTags).mockReset();
    vi.mocked(fetchSeriesTombstones).mockResolvedValue([]);
  });

  it("renders series cards with single count badge, manual-only label, accessible names and URL sync", async () => {
    vi.mocked(fetchSeries).mockResolvedValue({
      items: [
        {
          id: 11,
          name: "Harbor Tales",
          match_key: "s::a::harbor",
          name_manual: false,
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
        { id: 30, name: "Big Anthology", count: 14 },
        { id: 31, name: "Small Story", count: 3 },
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

    await seriesLinks[0].trigger("contextmenu");
    await flushPromises();
    expect(wrapper.find('[data-testid="tag-menu"]').exists()).toBe(false);
  });
});
