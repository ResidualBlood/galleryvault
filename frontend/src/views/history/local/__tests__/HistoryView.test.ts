import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import HistoryView from "@/views/history/local/HistoryView.vue";
import HistoryRow from "@/views/history/local/HistoryRow.vue";
import * as historyApi from "@/api/history";
import { galleryThumbUrl } from "@/api/galleries";
import { i18n } from "@/i18n";

async function makeRouter(path = "/history") {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/history", name: "history", component: { template: "<div />" } },
      { path: "/gallery/:id", name: "gallery", component: { template: "<div />" } },
      { path: "/reader/:id/:page", name: "reader", component: { template: "<div />" } },
    ],
  });
  await router.push(path);
  await router.isReady();
  return router;
}

describe("HistoryView cover rendering", () => {
  afterEach(() => {
    localStorage.clear();
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("uses local library cover url in list, grid, and table views and hides cover for deleted entries", async () => {
    vi.spyOn(historyApi, "fetchHistory").mockResolvedValue({
      total: 2,
      page: 1,
      page_size: 24,
      items: [
        {
          gallery_id: 42,
          current_page: 2,
          total_pages: 10,
          last_read_at: "2026-12-25T01:00:00Z",
          title: "Active Work",
          display_title: "Active Work",
          raw_title: "Active Work",
          title_jpn: null,
          gid: 900042,
          category: "doujinshi",
          url: "/galleries/42",
          cover_url: galleryThumbUrl(42, 0),
        },
        {
          gallery_id: 99,
          current_page: 1,
          total_pages: 8,
          last_read_at: "2026-12-24T01:00:00Z",
          title: null,
          display_title: null,
          raw_title: null,
          title_jpn: null,
          gid: null,
          category: null,
          url: "/galleries/99",
          cover_url: null,
        },
      ],
    });

    const router = await makeRouter();
    const wrapper = mount(HistoryView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const activeRow = wrapper.find('.history-row[data-gallery-id="42"]');
    const deletedRow = wrapper.find('.history-row[data-gallery-id="99"]');
    expect(activeRow.find("img.history-row-card__image").attributes("src")).toBe(
      galleryThumbUrl(42, 0),
    );
    expect(deletedRow.find("img.history-row-card__image").exists()).toBe(false);
    expect(deletedRow.find(".history-row-card__no-cover").exists()).toBe(true);

    await wrapper.find('[data-view-mode="grid"]').trigger("click");
    await flushPromises();
    const activeCard = wrapper.find('.history-cell[data-gallery-id="42"]');
    const deletedCard = wrapper.find('.history-cell[data-gallery-id="99"]');
    expect(activeCard.find("img.gallery-card__image").attributes("src")).toBe(
      galleryThumbUrl(42, 0),
    );
    expect(deletedCard.find("img.gallery-card__image").exists()).toBe(false);
    expect(deletedCard.find(".gallery-card__placeholder").exists()).toBe(true);

    await wrapper.find('[data-view-mode="table"]').trigger("click");
    await flushPromises();
    const activeTableRow = wrapper.find('[data-testid="gallery-table-row"][data-id="42"]');
    const deletedTableRow = wrapper.find('[data-testid="gallery-table-row"][data-id="99"]');
    expect(activeTableRow.find("img.gallery-table-row__image").attributes("src")).toBe(
      galleryThumbUrl(42, 0),
    );
    expect(deletedTableRow.find("img.gallery-table-row__image").exists()).toBe(false);
    expect(deletedTableRow.find(".gallery-table-row__cover-empty").exists()).toBe(true);

    wrapper.unmount();
  });

  it("falls back to no cover when HistoryRow thumbnail fails to load", async () => {
    const router = await makeRouter();
    const wrapper = mount(HistoryRow, {
      props: {
        item: {
          id: 42,
          gid: 900042,
          token: null,
          title: "Broken Cover",
          category: "manga",
          page_count: 10,
          cover_url: galleryThumbUrl(42, 0),
          tags: [],
        },
        entry: {
          gallery_id: 42,
          current_page: 2,
          total_pages: 10,
          last_read_at: "2026-12-25T01:00:00Z",
          title: "Broken Cover",
          display_title: "Broken Cover",
          raw_title: "Broken Cover",
          title_jpn: null,
          gid: 900042,
          category: "manga",
          url: "/galleries/42",
          cover_url: galleryThumbUrl(42, 0),
        },
      },
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const img = wrapper.find("img.history-row-card__image");
    expect(img.exists()).toBe(true);
    await img.trigger("error");
    await flushPromises();

    expect(wrapper.find("img.history-row-card__image").exists()).toBe(false);
    expect(wrapper.find(".history-row-card__no-cover").exists()).toBe(true);
    wrapper.unmount();
  });
});
