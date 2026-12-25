import { describe, expect, it } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import GalleryCard from "../../GalleryCard.vue";
import { i18n } from "@/i18n";
import type { GalleryItem } from "@/api/library";

const Stub = { template: "<div />" };

function makeItem(overrides: Partial<GalleryItem> = {}): GalleryItem {
  return {
    id: 42,
    gid: 9001,
    token: "abc123",
    title: "Obsidian Gallery",
    category: "doujinshi",
    page_count: 20,
    cover_url: "/covers/42.jpg",
    tags: [{ namespace: "artist", name: "alpha" }],
    tag_count: 1,
    uploader: "tester",
    posted_at: "2026-12-01T00:00:00Z",
    file_size: 1024 * 1024 * 15,
    reading_progress: 3,
    storage_tier: "cold",
    ...overrides,
  };
}

async function mountCard(props: Record<string, unknown>, slots: Record<string, string> = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/browse", name: "browse", component: Stub },
      { path: "/library", name: "library", component: Stub },
      { path: "/gallery/:id", name: "gallery", component: Stub },
      { path: "/reader/:id/:page", name: "reader", component: Stub },
      { path: "/online/g/:gid/:token", name: "online-detail", component: Stub },
    ],
  });
  await router.push("/library");
  await router.isReady();
  const wrapper = mount(GalleryCard, {
    props: { item: makeItem(), ...props },
    slots,
    global: { plugins: [createPinia(), router, i18n] },
  });
  await flushPromises();
  return wrapper;
}

describe("GalleryCard redesign", () => {
  it("displays 1-based reading progress and only marks hot tier (not cold)", async () => {
    const coldCard = await mountCard({ item: makeItem({ storage_tier: "cold", reading_progress: 3 }) });
    expect(coldCard.get('[data-corner="pages"]').text()).toContain("4/20");
    expect(coldCard.find('[data-testid="card-hot-badge"]').exists()).toBe(false);
    expect(coldCard.find('[data-testid="card-tag-overlay"]').exists()).toBe(false);
    expect(coldCard.find('[data-testid="card-quickbar"]').exists()).toBe(true);
    coldCard.unmount();

    const hotCard = await mountCard({ item: makeItem({ storage_tier: "hot" }) });
    expect(hotCard.find('[data-testid="card-hot-badge"]').exists()).toBe(true);
    hotCard.unmount();
  });

  it("keeps selectable checkbox, actions slot, and tag sheet trigger accessible", async () => {
    const wrapper = await mountCard(
      { selectable: true, selected: false },
      { actions: '<span data-testid="custom-action">Act</span>' },
    );

    expect(wrapper.find('[data-testid="custom-action"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="card-quick-read"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="card-tags-trigger"]').exists()).toBe(true);

    const checkbox = wrapper.get('[data-corner="select"] input[type="checkbox"]');
    await checkbox.setValue(true);
    expect(wrapper.emitted("select")).toEqual([[42, true]]);

    wrapper.unmount();
  });

  it("shows page 1 progress and read state when has_reading_progress is true at index 0", async () => {
    const historyPageOne = await mountCard({
      item: makeItem({ reading_progress: 0, has_reading_progress: true, page_count: 12 }),
    });
    expect(historyPageOne.get('[data-corner="pages"]').text()).toContain("1/12");
    expect(historyPageOne.find(".gallery-card__progress").exists()).toBe(true);
    expect(historyPageOne.get('[data-testid="card-read-state"]').attributes("aria-label")).not.toBe(
      "",
    );
    expect(historyPageOne.find(".gallery-card__status-dot").exists()).toBe(false);
    historyPageOne.unmount();
  });
});
