import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import DownloadsView from "../DownloadsView.vue";
import {
  fetchDownloads,
  fetchPauseState,
  fetchQuota,
  retryAllDownloads,
} from "@/api/downloads";
import { ensureAppSettings } from "@/composables/useAppSettings";
import { i18n } from "@/i18n";

vi.mock("@/api/downloads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/downloads")>();
  return {
    ...actual,
    fetchDownloads: vi.fn(),
    fetchQuota: vi.fn(),
    fetchPauseState: vi.fn(),
    retryAllDownloads: vi.fn(),
  };
});

vi.mock("@/composables/useAppSettings", () => ({
  ensureAppSettings: vi.fn(),
}));

const Stub = { template: "<div />" };

describe("DownloadsView redesign", () => {
  beforeEach(() => {
    vi.mocked(fetchDownloads).mockReset();
    vi.mocked(fetchQuota).mockReset();
    vi.mocked(fetchPauseState).mockReset();
    vi.mocked(retryAllDownloads).mockReset();
    vi.mocked(ensureAppSettings).mockReset();

    vi.mocked(fetchPauseState).mockResolvedValue(false);
    vi.mocked(ensureAppSettings).mockResolvedValue({ download_concurrency: 3 } as never);
    vi.mocked(fetchQuota).mockResolvedValue({
      gp: 301681000,
      image_limit: { current: 4200, limit: 5000 },
      image_limits: null,
      checked_at: null,
      error: null,
      cached: false,
    });
    vi.mocked(fetchDownloads).mockResolvedValue({
      total: 3,
      page: 1,
      page_size: 24,
      counts: {
        all: 10,
        pending: 2,
        downloading: 1,
        completed: 5,
        success: 5,
        failed: 2,
        cancelled: 0,
        ingesting: 0,
        ingest_failed: 1,
      },
      items: [
        {
          id: 1,
          gid: 101,
          title: "Active download",
          status: "downloading",
          current_page: 5,
          total_pages: 20,
          speed: 1024 * 1024,
          eta_seconds: 15,
        },
        {
          id: 2,
          gid: 102,
          title: "Ingest failed task",
          status: "failed",
          ingest_status: "failed",
          error_message: "disk busy",
        },
        {
          id: 3,
          gid: 103,
          gallery_id: null,
          title: "Done without local gallery",
          status: "success",
          total_pages: 40,
          size_bytes: 1024 * 1024 * 50,
          finished_at: "2026-12-23T12:00:00Z",
        },
      ],
    });
    vi.mocked(retryAllDownloads).mockResolvedValue(2);
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("uses live counts, real concurrency, thousand-formatted GP, >80% quota warning, and scoped failed retry", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/downloads", name: "downloads", component: Stub },
        { path: "/gallery/:id", name: "gallery", component: Stub },
      ],
    });
    await router.push("/downloads");
    await router.isReady();

    const wrapper = mount(DownloadsView, {
      attachTo: document.body,
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    // Counts returned inline — zero extra page_size=1 status probes fired.
    expect(
      vi
        .mocked(fetchDownloads)
        .mock.calls.some((call) => call[0]?.page_size === 1),
    ).toBe(false);
    expect(wrapper.get('[data-testid="downloads-scheduler"]').text()).toContain("1 / 3");
    expect(wrapper.get('[data-testid="downloads-gp"]').text()).toContain("301,681,000");
    expect(wrapper.get('[data-testid="downloads-quota"]').classes()).toContain(
      "downloads__pill--warn",
    );
    expect(wrapper.get('[data-testid="kpi-failed"]').text()).toContain("2");
    expect(wrapper.get('[data-testid="kpi-failed"]').text()).toContain("含入库失败 1 项");

    // Completed row hides progressbar and hides "Read" button when gallery_id is null.
    const doneRow = wrapper.get('[data-task-id="3"]');
    expect(doneRow.find('[role="progressbar"]').exists()).toBe(false);
    expect(doneRow.find('[data-testid="downloads-open"]').exists()).toBe(false);

    // Retry failed button opens confirmation and sends statuses: ["failed"].
    await wrapper.get('[data-testid="downloads-retry-failed"]').trigger("click");
    await flushPromises();
    const confirm = document.body.querySelector(
      '[data-testid="downloads-retry-failed-confirm"]',
    ) as HTMLButtonElement;
    expect(confirm).not.toBeNull();
    confirm.click();
    await flushPromises();

    expect(retryAllDownloads).toHaveBeenCalledWith({ statuses: ["failed"] });
    wrapper.unmount();
  });
});
