import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import HistoryRow from "@/views/history/local/HistoryRow.vue";
import OnlineContinue from "@/views/history/online/OnlineContinue.vue";
import { fetchOnlineHistory } from "@/api/eh-reader";
import { i18n } from "@/i18n";

vi.mock("@/api/eh-reader", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/eh-reader")>();
  return { ...actual, fetchOnlineHistory: vi.fn() };
});

describe("coverSrc sanitization across views", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("drops unsafe cover URLs in HistoryRow", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/history", name: "history", component: { template: "<div />" } },
        { path: "/gallery/:id", name: "gallery", component: { template: "<div />" } },
        { path: "/reader/:id/:page", name: "reader", component: { template: "<div />" } },
      ],
    });
    await router.push("/history");
    await router.isReady();

    const wrapper = mount(HistoryRow, {
      props: {
        item: {
          id: 1,
          gid: 10,
          token: "t",
          title: "Bad Cover",
          category: "manga",
          page_count: 10,
          cover_url: "javascript:alert(1)",
          tags: [],
        },
        entry: {
          gallery_id: 1,
          current_page: 2,
          total_pages: 10,
          last_read_at: "2026-01-01T00:00:00Z",
          title: "Bad Cover",
          display_title: "Bad Cover",
          raw_title: null,
          title_jpn: null,
          gid: 10,
          category: "manga",
          url: "",
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(wrapper.find(".history-row-card__image").exists()).toBe(false);
    wrapper.unmount();
  });

  it("drops unsafe thumb URLs in OnlineContinue", async () => {
    vi.mocked(fetchOnlineHistory).mockResolvedValue({
      page: 1,
      page_size: 8,
      total: 1,
      items: [
        {
          gid: 100,
          token: "tok",
          title: "Unsafe Online",
          thumb: "javascript:alert(1)",
          page: 2,
          total_pages: 10,
        },
      ],
    });
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/browse", name: "browse", component: { template: "<div />" } },
        {
          path: "/online/g/:gid/:token/read/:page",
          name: "online-reader",
          component: { template: "<div />" },
        },
      ],
    });
    await router.push("/browse");
    await router.isReady();

    const wrapper = mount(OnlineContinue, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(wrapper.find("img.online-continue__thumb").exists()).toBe(false);
    wrapper.unmount();
  });
});
