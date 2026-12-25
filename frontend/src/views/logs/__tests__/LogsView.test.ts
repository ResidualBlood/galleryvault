import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import { fetchBackgroundLogs, fetchSystemLogs } from "@/api/system";
import LogsView from "@/views/logs/LogsView.vue";
import { ensureSystemMessages } from "@/components/system/messages";
import { i18n } from "@/i18n";

vi.mock("@/api/system", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/system")>();
  return {
    ...actual,
    fetchBackgroundLogs: vi.fn(),
    fetchSystemLogs: vi.fn(),
  };
});

ensureSystemMessages();

const Stub = { template: "<div />" };

describe("LogsView task names", () => {
  let activeWrapper: ReturnType<typeof mount> | null = null;

  beforeEach(() => {
    vi.mocked(fetchBackgroundLogs).mockReset();
    vi.mocked(fetchSystemLogs).mockReset();
    vi.mocked(fetchSystemLogs).mockResolvedValue({ logs: [], level: "INFO", log_mode: "memory" });
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    activeWrapper?.unmount();
    activeWrapper = null;
  });

  it("renders localized zh and en names for dedup-compute and dedup-verify", async () => {
    vi.mocked(fetchBackgroundLogs).mockResolvedValue({
      running: [
        {
          task: "dedup-compute",
          started_at: "2026-12-24T00:00:00Z",
          done: 120,
          total: 200,
          stage: "fingerprints",
        },
      ],
      finished: [
        {
          task: "dedup-verify",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:10Z",
          done: 18,
          total: 18,
        },
      ],
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/logs", name: "logs", component: Stub }],
    });
    await router.push("/logs");
    await router.isReady();

    activeWrapper = mount(LogsView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(activeWrapper.get('[data-testid="logs-running-row"]').text()).toContain("查重数据计算");
    expect(activeWrapper.get('[data-testid="logs-finished-row"]').text()).toContain("查重切换前核对");

    i18n.global.locale.value = "en";
    await nextTick();
    await flushPromises();

    expect(activeWrapper.get('[data-testid="logs-running-row"]').text()).toContain(
      "Duplicate data computation",
    );
    expect(activeWrapper.get('[data-testid="logs-finished-row"]').text()).toContain(
      "Duplicate pre-switch check",
    );
  });

  it("renders localized zh and en names for calibrate-storage and other background tasks", async () => {
    vi.mocked(fetchBackgroundLogs).mockResolvedValue({
      running: [],
      finished: [
        {
          task: "calibrate-storage",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:01Z",
          done: 1,
          total: 1,
        },
        {
          task: "translation",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:02Z",
          done: 1,
          total: 1,
        },
        {
          task: "favorites-check",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:03Z",
          done: 1,
          total: 1,
        },
        {
          task: "series-rebuild",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:04Z",
          done: 1,
          total: 1,
        },
        {
          task: "integrity",
          status: "success",
          started_at: "2026-12-24T00:00:00Z",
          completed_at: "2026-12-24T00:00:05Z",
          done: 1,
          total: 1,
        },
      ],
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/logs", name: "logs", component: Stub }],
    });
    await router.push("/logs");
    await router.isReady();

    activeWrapper = mount(LogsView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    const zhText = activeWrapper.text();
    expect(zhText).toContain("存储用量校准");
    expect(zhText).toContain("标签翻译更新");
    expect(zhText).toContain("收藏夹检查");
    expect(zhText).toContain("重建系列");
    expect(zhText).toContain("缺页体检");
    expect(zhText).not.toContain("calibrate-storage");

    i18n.global.locale.value = "en";
    await nextTick();
    await flushPromises();

    const enText = activeWrapper.text();
    expect(enText).toContain("Storage usage calibration");
    expect(enText).toContain("Tag translation update");
    expect(enText).toContain("Favorites check");
    expect(enText).toContain("Rebuild series");
    expect(enText).toContain("Integrity scan");
    expect(enText).not.toContain("calibrate-storage");
  });
});
