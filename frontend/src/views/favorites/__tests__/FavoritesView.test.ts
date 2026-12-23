import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import FavoritesView from "../FavoritesView.vue";
import {
  convertMinutesToUnit,
  intervalToMinutes,
  splitIntervalMinutes,
} from "../interval";
import {
  fetchFavoriteCategories,
  fetchFavoriteCheckStatus,
  saveFavoriteMonitorSettings,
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
    saveFavoriteMonitorSettings: vi.fn(),
  };
});

const Stub = { template: "<div />" };

describe("FavoritesView interval helpers", () => {
  it("converts minutes losslessly across days, hours, and minutes", () => {
    expect(splitIntervalMinutes(4320)).toEqual({ value: 3, unit: "days" });
    expect(splitIntervalMinutes(720)).toEqual({ value: 12, unit: "hours" });
    expect(splitIntervalMinutes(90)).toEqual({ value: 90, unit: "minutes" });
    expect(splitIntervalMinutes(10)).toEqual({ value: 10, unit: "minutes" });

    expect(intervalToMinutes(3, "days")).toBe(4320);
    expect(intervalToMinutes(12, "hours")).toBe(720);
    expect(intervalToMinutes(5, "minutes")).toBe(10);
    expect(convertMinutesToUnit(4320, "hours")).toBe(72);
    expect(convertMinutesToUnit(90, "minutes")).toBe(90);
  });
});

describe("FavoritesView redesign and syncNames", () => {
  beforeEach(() => {
    vi.mocked(fetchFavoriteCategories).mockReset();
    vi.mocked(fetchFavoriteCheckStatus).mockReset();
    vi.mocked(syncFavoriteCategoryNames).mockReset();
    vi.mocked(saveFavoriteMonitorSettings).mockReset();
    vi.mocked(fetchFavoriteCheckStatus).mockResolvedValue({ running: false, categories: {} });
    vi.mocked(saveFavoriteMonitorSettings).mockResolvedValue(undefined);
    i18n.global.locale.value = "zh";
  });

  it("renders KPIs, supports unit conversion, undo, and preserves edits across syncNames", async () => {
    vi.mocked(fetchFavoriteCategories)
      .mockResolvedValueOnce([
        {
          favcat: 0,
          name: "Old Name",
          cloud_count: 10,
          local_count: 8,
          cloud_size: 1024 * 1024 * 100,
          local_size: 1024 * 1024 * 80,
          enabled: false,
          mode: "incremental",
          poll_interval_minutes: 4320,
        },
      ])
      .mockResolvedValueOnce([
        {
          favcat: 0,
          name: "Renamed Cloud Folder",
          cloud_count: 12,
          local_count: 8,
          cloud_size: 1024 * 1024 * 120,
          local_size: 1024 * 1024 * 80,
          enabled: false,
          mode: "incremental",
          poll_interval_minutes: 4320,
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

    // Real KPIs & 4320 min -> 3 days.
    expect(wrapper.get('[data-testid="fav-kpi-missing"]').text()).toContain("2");
    const row = wrapper.get('[data-testid="favcat-row"]');
    expect(
      (row.get('[data-testid="favcat-interval-value"] input').element as HTMLInputElement).value,
    ).toBe("3");
    expect(
      (row.get('[data-testid="favcat-interval-unit"] select').element as HTMLSelectElement).value,
    ).toBe("days");
    expect(row.find('[data-testid="favcat-backfill"]').attributes("href")).toBe(
      "/favorites/0?state=cloud",
    );

    // Edit enabled + mode + interval unit/value without saving.
    await row.get('[data-testid="favcat-enabled"]').trigger("click");
    await row.get('[data-testid="favcat-mode"] select').setValue("force");
    await row.get('[data-testid="favcat-interval-unit"] select').setValue("minutes");
    await row.get('[data-testid="favcat-interval-value"] input').setValue("90");

    expect(wrapper.get('[data-testid="favorites-save-bar"]').text()).toContain("已修改 1 项");

    // Sync names from cloud: name updates, unsaved edits remain intact.
    await wrapper.get('[data-testid="favorites-sync"]').trigger("click");
    await flushPromises();

    expect(row.get(".favcats__name-text").text()).toBe("Renamed Cloud Folder");
    expect(row.get('[data-testid="favcat-enabled"]').attributes("aria-checked")).toBe("true");
    expect(
      (row.get('[data-testid="favcat-mode"] select').element as HTMLSelectElement).value,
    ).toBe("force");
    expect(
      (row.get('[data-testid="favcat-interval-value"] input').element as HTMLInputElement).value,
    ).toBe("90");
    expect(wrapper.find('[data-testid="favorites-save-bar"]').exists()).toBe(true);

    // Undo restores baseline values and hides the save bar.
    await wrapper.get('[data-testid="favorites-undo"]').trigger("click");
    await flushPromises();

    expect(row.get('[data-testid="favcat-enabled"]').attributes("aria-checked")).toBe("false");
    expect(
      (row.get('[data-testid="favcat-interval-value"] input').element as HTMLInputElement).value,
    ).toBe("3");
    expect(wrapper.find('[data-testid="favorites-save-bar"]').exists()).toBe(false);

    wrapper.unmount();
  });
});
