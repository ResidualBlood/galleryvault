import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import OnlineDetailView from "../detail/OnlineDetailView.vue";
import OnlineListView from "../list/OnlineListView.vue";
import OnlineReaderView from "../reader/OnlineReaderView.vue";
import OnlineReaderShell from "../reader/OnlineReaderShell.vue";
import { fetchOnlineDetail, fetchOnlinePages, searchOnline } from "@/api/eh";
import { fetchOnlineProgress, resolveOnlinePage, saveOnlineProgress } from "@/api/eh-reader";
import { OnlineDirectPageSource } from "@/reader/sources";
import { i18n } from "@/i18n";

vi.mock("@/api/eh", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/eh")>();
  return {
    ...actual,
    fetchOnlineDetail: vi.fn(),
    fetchOnlinePages: vi.fn(),
    searchOnline: vi.fn(),
  };
});

vi.mock("@/api/eh-reader", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/eh-reader")>();
  return {
    ...actual,
    fetchOnlineProgress: vi.fn(),
    resolveOnlinePage: vi.fn(),
    saveOnlineProgress: vi.fn(),
  };
});

const DETAIL = {
  state: "ok",
  gallery: {
    gid: 9001,
    token: "abc123",
    title: "Online Sample",
    title_jpn: null,
    category: "manga",
    thumb: "https://ehgt.org/t/9001.jpg",
    uploader: "tester",
    posted: "2026-01-01",
    pages: 10,
    file_size: 1024,
    rating: 4.5,
    tags: [],
    favorited: false,
    favcat: null,
    in_library: false,
    gallery_id: null,
    newer: null,
    download: null,
  },
};

describe("Online detail first thumbnail and OnlineReaderShell source cleanup", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(fetchOnlineDetail).mockResolvedValue(DETAIL as never);
    vi.mocked(fetchOnlinePages).mockResolvedValue({
      state: "ok",
      per_page: 20,
      items: [
        { index: 0, thumb: null },
        { index: 1, thumb: null },
      ],
    } as never);
    vi.mocked(fetchOnlineProgress).mockResolvedValue({ page: 5, total_pages: 10 });
    vi.mocked(resolveOnlinePage).mockResolvedValue({
      state: "ok",
      page: 1,
      url: "https://node0.hath.network:8443/1.jpg",
      width: 800,
      height: 1200,
      expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    vi.mocked(saveOnlineProgress).mockResolvedValue(null);
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("opens page 1 explicitly from the first thumbnail instead of jumping to saved progress", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/online", name: "online", component: { template: "<div />" } },
        { path: "/online/g/:gid/:token", name: "online-detail", component: OnlineDetailView },
        {
          path: "/online/g/:gid/:token/read/:page",
          name: "online-reader",
          component: OnlineReaderView,
        },
      ],
    });
    await router.push("/online/g/9001/abc123");
    await router.isReady();

    const detailWrapper = mount(OnlineDetailView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const firstThumb = detailWrapper.get('[data-page="1"]');
    expect(firstThumb.attributes("href")).toBe("#/online/g/9001/abc123/read/0?exact=1");
    await firstThumb.trigger("click");
    await flushPromises();

    expect(router.currentRoute.value.name).toBe("online-reader");
    expect(router.currentRoute.value.params.page).toBe("0");
    expect(router.currentRoute.value.query.exact).toBe("1");

    const readerWrapper = mount(OnlineReaderView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(readerWrapper.get('[data-testid="online-reader"]').attributes("data-page")).toBe("0");
    expect(fetchOnlineProgress).not.toHaveBeenCalled();

    readerWrapper.unmount();
    detailWrapper.unmount();
  });

  it("still resumes saved progress when visiting /read/0 without exact=1", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/online", name: "online", component: { template: "<div />" } },
        { path: "/online/g/:gid/:token", name: "online-detail", component: OnlineDetailView },
        {
          path: "/online/g/:gid/:token/read/:page",
          name: "online-reader",
          component: OnlineReaderView,
        },
      ],
    });
    await router.push("/online/g/9001/abc123/read/0");
    await router.isReady();

    const readerWrapper = mount(OnlineReaderView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(fetchOnlineProgress).toHaveBeenCalledTimes(1);
    expect(readerWrapper.get('[data-testid="online-reader"]').attributes("data-page")).toBe("4");
    readerWrapper.unmount();
  });

  it("disposes the replaced OnlineDirectPageSource immediately when switching image mode", async () => {
    const disposedPageCounts: Array<number | null> = [];
    const origDispose = OnlineDirectPageSource.prototype.dispose;
    vi.spyOn(OnlineDirectPageSource.prototype, "dispose").mockImplementation(function (
      this: OnlineDirectPageSource,
    ) {
      disposedPageCounts.push(this.pageCount);
      return origDispose.call(this);
    });
    const wrapper = mount(OnlineReaderShell, {
      props: { gid: 9001, token: "abc123", initialPage: 0 },
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    expect(disposedPageCounts).toEqual([0]);

    await wrapper
      .get('[data-testid="online-reader-mode-control"] [data-segmented-value="proxy"]')
      .trigger("click");
    await flushPromises();

    expect(disposedPageCounts).toEqual([0, 10]);
    wrapper.unmount();
  });

  it("renders account-timezone posted_text identically on online list and detail without shifting date", async () => {
    vi.mocked(searchOnline).mockResolvedValue({
      state: "ok",
      items: [
        {
          gid: 9001,
          token: "abc123",
          title: "Account TZ Sample",
          category: "manga",
          pages: 10,
          rating: 4.5,
          tags: [],
          uploader: "tester",
          posted: 1794514740,
          posted_text: "2026-11-12 20:19",
          in_library: false,
          favorited: false,
        },
        {
          gid: 9002,
          token: "def456",
          title: "Early Morning Account TZ",
          category: "manga",
          pages: 12,
          rating: 4.0,
          tags: [],
          uploader: "tester",
          posted: 1794442740,
          posted_text: "2026-11-12 00:19",
          in_library: false,
          favorited: false,
        },
      ],
      next: null,
      prev: null,
    } as never);
    vi.mocked(fetchOnlineDetail).mockResolvedValue({
      state: "ok",
      gallery: {
        ...DETAIL.gallery,
        posted: 1794514740,
        posted_text: "2026-11-12 20:19",
      },
    } as never);

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/online", name: "online", component: OnlineListView },
        { path: "/online/g/:gid/:token", name: "online-detail", component: OnlineDetailView },
        {
          path: "/online/g/:gid/:token/read/:page",
          name: "online-reader",
          component: OnlineReaderView,
        },
      ],
    });
    await router.push("/online");
    await router.isReady();

    const listWrapper = mount(OnlineListView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const metas = listWrapper.findAll('[data-testid="online-row-meta"]').map((el) => el.text());
    expect(metas).toHaveLength(2);
    expect(metas[0]).toContain("2026-11-12");
    expect(metas[0]).not.toContain("2026-11-13");
    expect(metas[1]).toContain("2026-11-12");
    expect(metas[1]).not.toContain("2026-11-11");
    listWrapper.unmount();

    await router.push("/online/g/9001/abc123");
    await router.isReady();
    const detailWrapper = mount(OnlineDetailView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(detailWrapper.text()).toContain("2026年11月12日");
    expect(detailWrapper.text()).not.toContain("2026年11月13日");
    detailWrapper.unmount();
  });
});
