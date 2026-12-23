import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import FavoritesView from "../FavoritesView.vue";
import {
  fetchFavoriteCategories,
  fetchFavoriteCheckStatus,
  syncFavoriteCategoryNames,
} from "@/api/favorites";
import { i18n } from "@/i18n";

vi.mock("@/api/favorites", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/favorites")>();
  return {
    ...actual,
    fetchFavoriteCategories: vi.fn(),
    fetchFavoriteCheckStatus: vi.fn(),
    syncFavoriteCategoryNames: vi.fn(),
  };
});

const Stub = { template: "<div />" };

describe("FavoritesView syncNames", () => {
  beforeEach(() => {
    vi.mocked(fetchFavoriteCategories).mockReset();
    vi.mocked(fetchFavoriteCheckStatus).mockReset();
    vi.mocked(syncFavoriteCategoryNames).mockReset();
    vi.mocked(fetchFavoriteCheckStatus).mockResolvedValue({ running: false, categories: {} });
  });

  it("updates folder names without discarding unsaved enabled/mode/interval edits", async () => {
    vi.mocked(fetchFavoriteCategories)
      .mockResolvedValueOnce([
        {
          favcat: 0,
          name: "Old Name",
          cloud_count: 10,
          local_count: 8,
          cloud_size: 100,
          local_size: 80,
          enabled: false,
          mode: "incremental",
          poll_interval_minutes: 720,
        },
      ])
      .mockResolvedValueOnce([
        {
          favcat: 0,
          name: "Renamed Cloud Folder",
          cloud_count: 12,
          local_count: 8,
          cloud_size: 120,
          local_size: 80,
          enabled: false,
          mode: "incremental",
          poll_interval_minutes: 720,
        },
      ]);
    vi.mocked(syncFavoriteCategoryNames).mockResolvedValue(undefined);

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/favorites", name: "favorites", component: Stub },
        { path: "/favorites/:id", name: "favlist", component: Stub },
        { path: "/updates", name: "updates", component: Stub },
      ],
    });
    await router.push("/favorites");
    await router.isReady();

    const wrapper = mount(FavoritesView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    // Edit enabled + mode + interval without saving.
    const row = wrapper.get('[data-testid="favcat-row"]');
    await row.get('[data-testid="favcat-enabled"]').trigger("click");
    await row.get('[data-testid="favcat-mode"] select').setValue("force");
    const intervalInput = row.get('[data-testid="favcat-interval"] input');
    await intervalInput.setValue("90");
    await intervalInput.trigger("change");

    expect(wrapper.get('[data-testid="favorites-save"]').attributes("disabled")).toBeUndefined();

    // Sync names from cloud: name updates, unsaved edits remain intact.
    await wrapper.get('[data-testid="favorites-sync"]').trigger("click");
    await flushPromises();

    expect(row.get(".favcats__name-link").text()).toBe("Renamed Cloud Folder");
    expect(row.get('[data-testid="favcat-enabled"]').attributes("aria-checked")).toBe("true");
    expect((row.get('[data-testid="favcat-mode"] select').element as HTMLSelectElement).value).toBe("force");
    expect((row.get('[data-testid="favcat-interval"] input').element as HTMLInputElement).value).toBe("90");
    expect(wrapper.get('[data-testid="favorites-save"]').attributes("disabled")).toBeUndefined();

    wrapper.unmount();
  });
});
