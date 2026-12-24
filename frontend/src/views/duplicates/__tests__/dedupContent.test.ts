import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import { ApiError } from "@/api/client";
import {
  DEDUP_DELETE_BATCH_BYTES,
  DEDUP_DELETE_TIMEOUT_MS,
  executeDedupDeletes,
  fetchCrossGidDuplicates,
  fetchDedupEngine,
  fetchFavoriteDuplicatesStatus,
  fetchLibraryDuplicates,
  planDedupDeleteBatches,
  removeFavorites,
  resolveLibraryDuplicate,
  submitDedupDecision,
  type DedupDeleteTarget,
} from "@/api/duplicates";
import {
  canRetryDeleteResult,
  deleteResultRemainingFiles,
  describeContentUnfavOutcome,
  formatDeleteResultReason,
  linkEvidenceLabel,
  resolveEmptyPageFallback,
} from "@/views/duplicates/components/dedupContentHelpers";
import CrossGidView from "@/views/duplicates/CrossGidView.vue";
import DuplicatesView from "@/views/duplicates/DuplicatesView.vue";
import FavoriteDuplicatesView from "@/views/duplicates/FavoriteDuplicatesView.vue";
import DedupEnginePanel from "@/views/settings/DedupEnginePanel.vue";
import { useUiStore } from "@/stores/ui";
import { ensureMaintenanceMessages } from "@/views/updates/i18n";
import { ensureSettingsMessages } from "@/views/settings/messages";
import { i18n } from "@/i18n";

vi.mock("@/api/duplicates", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/duplicates")>();
  return {
    ...actual,
    fetchCrossGidDuplicates: vi.fn(),
    fetchFavoriteDuplicatesStatus: vi.fn(),
    fetchLibraryDuplicates: vi.fn(),
    removeFavorites: vi.fn(),
    resolveLibraryDuplicate: vi.fn(),
    submitDedupDecision: vi.fn(),
    revokeDedupDecision: vi.fn(),
    deleteDuplicateBatch: vi.fn(),
    executeDedupDeletes: vi.fn(actual.executeDedupDeletes),
    fetchDedupEngine: vi.fn(),
    startDedupVerify: vi.fn(),
  };
});

ensureMaintenanceMessages();
ensureSettingsMessages();

const Stub = { template: "<div />" };
const GiB = 1024 * 1024 * 1024;

function target(gid: number, keeperGid: number, keeperSize: number): DedupDeleteTarget {
  return {
    gid,
    keeper_gid: keeperGid,
    title: `Synthetic Copy ${gid}`,
    keeper_title: `Synthetic Keeper ${keeperGid}`,
    keeper_file_size: keeperSize,
    file_size: 100 * 1024 * 1024,
  };
}

describe("dedup delete batching and timeout handling (Assertion 27)", () => {
  it("deduplicates keeper bytes within a batch and splits at 2 GiB", () => {
    const items = [
      target(101, 200, 1.2 * GiB),
      target(102, 200, 1.2 * GiB), // same keeper -> still 1.2 GiB
      target(103, 201, 0.7 * GiB), // 1.2 + 0.7 = 1.9 GiB <= 2 GiB
      target(104, 202, 0.5 * GiB), // 1.9 + 0.5 = 2.4 GiB -> new batch
    ];

    const batches = planDedupDeleteBatches(items);
    expect(batches).toHaveLength(2);
    expect(batches[0].map((item) => item.gid)).toEqual([101, 102, 103]);
    expect(batches[1].map((item) => item.gid)).toEqual([104]);
  });

  it("isolates an oversized keeper (> 2 GiB) in its own batch", () => {
    const items = [
      target(101, 200, 0.5 * GiB),
      target(102, 300, 3.0 * GiB),
      target(103, 300, 3.0 * GiB),
      target(104, 201, 0.5 * GiB),
    ];

    const batches = planDedupDeleteBatches(items, { maxBytes: DEDUP_DELETE_BATCH_BYTES });
    expect(batches).toHaveLength(3);
    expect(batches[0].map((item) => item.gid)).toEqual([101]);
    expect(batches[1].map((item) => item.gid)).toEqual([102, 103]);
    expect(batches[2].map((item) => item.gid)).toEqual([104]);
  });

  it("caps each batch at 20 items even when keeper sizes are small", () => {
    const items = Array.from({ length: 25 }, (_, index) =>
      target(1000 + index, 9000, 10 * 1024 * 1024),
    );
    const batches = planDedupDeleteBatches(items);
    expect(batches).toHaveLength(2);
    expect(batches[0]).toHaveLength(20);
    expect(batches[1]).toHaveLength(5);
  });

  it("passes 110s timeout and marks timeout without failing when request times out", async () => {
    const seenTimeouts: Array<number | undefined> = [];
    const sendBatch = vi.fn(async (_items, _rmFav, opts: { timeoutMs?: number }) => {
      seenTimeouts.push(opts.timeoutMs);
      if (seenTimeouts.length === 1) {
        return {
          results: [{ gid: 101, keeper_gid: 200, status: "deleted", reason: null }],
          deleted: 1,
          rejected: 0,
          failed: 0,
        };
      }
      throw new ApiError("Request timed out", { code: "timeout" });
    });

    const summary = await executeDedupDeletes(
      [target(101, 200, 1.5 * GiB), target(102, 201, 1.5 * GiB)],
      { removeFavorite: false, sendBatch },
    );

    expect(seenTimeouts).toEqual([DEDUP_DELETE_TIMEOUT_MS, DEDUP_DELETE_TIMEOUT_MS]);
    expect(summary.batchesSent).toBe(2);
    expect(summary.batchesTotal).toBe(2);
    expect(summary.skippedCount).toBe(1);
    expect(summary.deleted).toBe(1);
    expect(summary.timedOut).toBe(true);
    expect(summary.errorMessage).toBe("");
  });
});

describe("resolveEmptyPageFallback (shared pagination guard)", () => {
  it("jumps to the last valid page when empty with totalGroups > 0 and never loops", () => {
    expect(
      resolveEmptyPageFallback({ page: 2, pageSize: 50, groupCount: 0, totalGroups: 50 }),
    ).toBe(1);
    expect(
      resolveEmptyPageFallback({ page: 5, pageSize: 50, groupCount: 0, totalGroups: 100 }),
    ).toBe(2);
    expect(
      resolveEmptyPageFallback({ page: 1, pageSize: 50, groupCount: 0, totalGroups: 50 }),
    ).toBeNull();
    expect(
      resolveEmptyPageFallback({ page: 2, pageSize: 50, groupCount: 0, totalGroups: 0 }),
    ).toBeNull();
    expect(
      resolveEmptyPageFallback({ page: 2, pageSize: 50, groupCount: 3, totalGroups: 53 }),
    ).toBeNull();
  });
});

describe("size_match evidence copy", () => {
  it("never renders size_match shared count as page count", () => {
    i18n.global.locale.value = "zh";
    const text = linkEvidenceLabel(
      {
        gid_a: 1,
        gid_b: 2,
        tier: "review",
        kind: "size_match",
        shared: 42,
        a_in_b: 0.94,
        b_in_a: 0.91,
      },
      i18n.global.t,
    );
    expect(text).toContain("页面大小吻合");
    expect(text).toContain("94%");
    expect(text).not.toContain("42");
    expect(text).not.toContain("共有");
  });

  it("formats finalized 2a96a53 delete reasons: same_file, extra_files(detail.files), favorite_sync_failed, cloud_removed steps, partial remaining, and retryability", () => {
    i18n.global.locale.value = "zh";
    const sameFile = formatDeleteResultReason(
      { gid: 11, keeper_gid: 22, status: "rejected", reason: "same_file" },
      i18n.global.t,
    );
    expect(sameFile).toContain("软链");

    const favSync = formatDeleteResultReason(
      {
        gid: 11,
        keeper_gid: 22,
        status: "failed",
        reason: "favorite_sync_failed",
        detail: { cloud_removed: true, favorite_synced: false },
      },
      i18n.global.t,
    );
    expect(favSync).toContain("云端收藏已移除");
    expect(favSync).toContain("本地收藏记录未更新成功");
    expect(canRetryDeleteResult({
      gid: 11,
      keeper_gid: 22,
      status: "failed",
      reason: "favorite_sync_failed",
      detail: { cloud_removed: true, favorite_synced: false },
    })).toBe(true);

    const cloudThenChanged = formatDeleteResultReason(
      {
        gid: 11,
        keeper_gid: 22,
        status: "failed",
        reason: "delete_failed",
        detail: { cloud_removed: true, favorite_synced: true },
      },
      i18n.global.t,
    );
    expect(cloudThenChanged).toContain("云端收藏已移除且本地收藏记录已同步");
    expect(cloudThenChanged).toContain("本地文件没有删");

    const keptFailure = {
      gid: 11,
      keeper_gid: 22,
      status: "failed" as const,
      reason: "delete_failed",
      detail: { files: "kept" as const, failed_paths: ["/library/a.cbz"] },
    };
    expect(formatDeleteResultReason(keptFailure, i18n.global.t)).toContain("文件完好");
    expect(canRetryDeleteResult(keptFailure)).toBe(true);

    const partialFailure = {
      gid: 11,
      keeper_gid: 22,
      status: "failed" as const,
      reason: "delete_failed",
      detail: {
        files: "partial" as const,
        remaining: ["001.jpg", "002.jpg"],
        remaining_count: 5,
        failed_paths: ["/library/a"],
      },
    };
    expect(formatDeleteResultReason(partialFailure, i18n.global.t)).toContain("回收站");
    expect(deleteResultRemainingFiles(partialFailure)).toEqual({
      files: ["001.jpg", "002.jpg"],
      total: 5,
    });
    expect(canRetryDeleteResult(partialFailure)).toBe(false);

    // extra_files strictly reads detail.files (no extra_files alias)
    const extraFilesZh = formatDeleteResultReason(
      {
        gid: 11,
        keeper_gid: 22,
        status: "rejected",
        reason: "extra_files",
        detail: { files: ["ComicInfo.xml", "readme.txt"] },
      },
      i18n.global.t,
    );
    expect(extraFilesZh).toContain("ComicInfo.xml");
    expect(extraFilesZh).toContain("先把这些文件另存");

    i18n.global.locale.value = "en";
    const extraFilesEn = formatDeleteResultReason(
      {
        gid: 11,
        keeper_gid: 22,
        status: "rejected",
        reason: "extra_files",
        detail: { files: ["ComicInfo.xml"] },
      },
      i18n.global.t,
    );
    expect(extraFilesEn).toContain("ComicInfo.xml");
    expect(extraFilesEn).toContain("Save those files first");
  });
});

describe("CrossGidView in content engine", () => {
  const DELETABLE_RESPONSE = {
    engine: "content" as const,
    ready: true,
    stale: true,
    count: 1,
    total_groups: 1,
    page: 1,
    page_size: 50,
    counts: { deletable: 1, version: 1, review: 2 },
    groups: [
      {
        id: null,
        key: "keep:9001",
        status: "open",
        tier: "deletable" as const,
        kind: "covered",
        keeper_gid: 9001,
        redundant_gids: [9002],
        links: [
          {
            gid_a: 9001,
            gid_b: 9002,
            tier: "deletable" as const,
            kind: "contained",
            redundant_gid: 9002,
            shared: 24,
          },
        ],
        items: [
          {
            gid: 9001,
            gallery_id: 1,
            title: "Synthetic Complete Edition",
            display_title: "Synthetic Complete Edition",
            page_count: 32,
            file_size: 500 * 1024 * 1024,
            role: "keeper" as const,
          },
          {
            gid: 9002,
            gallery_id: 2,
            title: "Synthetic Subset Copy",
            display_title: "Synthetic Subset Copy",
            page_count: 24,
            file_size: 300 * 1024 * 1024,
            role: "redundant" as const,
          },
        ],
      },
    ],
  };

  let activeWrapper: ReturnType<typeof mount> | null = null;

  async function mountCrossGid(initialPath = "/duplicates/cross-gid") {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/duplicates", name: "duplicates", component: Stub },
        { path: "/duplicates/favorites", name: "favorites-manage", component: Stub },
        { path: "/duplicates/cross-gid", name: "duplicates-cross-gid", component: Stub },
        { path: "/favorites/ignored", name: "favorites-ignored", component: Stub },
        { path: "/recycle", name: "recycle", component: Stub },
        { path: "/integrity", name: "integrity", component: Stub },
        { path: "/archive", name: "archive", component: Stub },
        { path: "/gallery/:id", name: "gallery", component: Stub },
        { path: "/reader/:id/:page", name: "reader", component: Stub },
        { path: "/online/g/:gid/:token", name: "online-detail", component: Stub },
      ],
    });
    await router.push(initialPath);
    await router.isReady();
    const pinia = createPinia();
    const wrapper = mount(CrossGidView, {
      attachTo: document.body,
      global: { plugins: [pinia, router, i18n] },
    });
    activeWrapper = wrapper;
    await flushPromises();
    return { wrapper, router };
  }

  beforeEach(() => {
    vi.mocked(fetchCrossGidDuplicates).mockReset();
    vi.mocked(removeFavorites).mockReset();
    vi.mocked(submitDedupDecision).mockReset();
    vi.mocked(executeDedupDeletes).mockReset();
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    activeWrapper?.unmount();
    activeWrapper = null;
    document.body.innerHTML = "";
  });

  it("shows stale banner, confirm dialog with delete/keep titles, and reloads after timeout", async () => {
    vi.mocked(fetchCrossGidDuplicates).mockResolvedValue(DELETABLE_RESPONSE);
    vi.mocked(executeDedupDeletes).mockResolvedValue({
      results: [],
      targets: [],
      deleted: 0,
      rejected: 0,
      failed: 0,
      removeFavorite: false,
      batchesSent: 1,
      batchesTotal: 1,
      skippedCount: 1,
      timedOut: true,
      deleteBusy: false,
      errorMessage: "",
    });

    const { wrapper } = await mountCrossGid();

    expect(wrapper.find('[data-testid="dedup-stale-banner"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-role-keeper-9001"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-delete-9001"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="dedup-delete-9002"]').exists()).toBe(true);
    // Both keeper and redundant items have inspect + preview links
    expect(wrapper.find('[data-testid="dedup-inspect-9001"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-preview-9001"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-inspect-9002"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-preview-9002"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("当前保留");
    expect(wrapper.get('[data-testid="dedup-group-count-keep:9001"]').text()).toBe("2 本");

    await wrapper.get('[data-testid="dedup-delete-9002"]').trigger("click");
    await flushPromises();

    const dialog = document.querySelector('[data-testid="dupxgid-content-delete-dialog"]');
    expect(dialog?.textContent).toContain("Synthetic Subset Copy");
    expect(dialog?.textContent).toContain("Synthetic Complete Edition");
    expect(dialog?.textContent).toContain("24 页");
    expect(dialog?.textContent).toContain("32 页");
    expect(dialog?.textContent).toContain("全部页面都在保留本里");

    const callsBefore = vi.mocked(fetchCrossGidDuplicates).mock.calls.length;
    const accept = dialog?.querySelector<HTMLButtonElement>('[data-testid="confirm-accept"]');
    accept?.click();
    await flushPromises();

    expect(executeDedupDeletes).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetchCrossGidDuplicates).mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it("reloads list when dismiss returns 409 group_changed", async () => {
    vi.mocked(fetchCrossGidDuplicates).mockResolvedValue(DELETABLE_RESPONSE);
    vi.mocked(submitDedupDecision).mockRejectedValue(
      new ApiError("Group changed", { status: 409, detail: { code: "group_changed" } }),
    );

    const { wrapper } = await mountCrossGid();
    const callsBefore = vi.mocked(fetchCrossGidDuplicates).mock.calls.length;

    await wrapper.get('[data-testid="dedup-dismiss-keep:9001"]').trigger("click");
    await flushPromises();

    expect(submitDedupDecision).toHaveBeenCalledWith({
      verdict: "distinct",
      group_key: "keep:9001",
      scope: "library",
      member_count: 2,
    });
    expect(vi.mocked(fetchCrossGidDuplicates).mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it("allows unfav-only for favorited members in content engine without deleting local files", async () => {
    const withFav = {
      ...DELETABLE_RESPONSE,
      groups: [
        {
          ...DELETABLE_RESPONSE.groups[0],
          items: [
            { ...DELETABLE_RESPONSE.groups[0].items[0], favorited: true },
            { ...DELETABLE_RESPONSE.groups[0].items[1], favorited: false },
          ],
        },
      ],
    };
    vi.mocked(fetchCrossGidDuplicates).mockResolvedValue(withFav);
    vi.mocked(removeFavorites).mockResolvedValue({
      cloud_ok: true,
      successful_gids: [9001],
    });

    const { wrapper } = await mountCrossGid();

    expect(wrapper.find('[data-testid="dedup-unfav-9001"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="dedup-unfav-9002"]').exists()).toBe(false);

    await wrapper.get('[data-testid="dedup-unfav-9001"]').trigger("click");
    await flushPromises();

    const dialog = document.querySelector('[data-testid="dupxgid-content-unfav-dialog"]');
    expect(dialog?.textContent).toContain("本地文件会保留");

    const loadsBefore = vi.mocked(fetchCrossGidDuplicates).mock.calls.length;
    dialog?.querySelector<HTMLButtonElement>('[data-testid="confirm-accept"]')?.click();
    await flushPromises();

    expect(removeFavorites).toHaveBeenCalledWith([9001], false);
    expect(vi.mocked(fetchCrossGidDuplicates).mock.calls.length).toBeGreaterThan(loadsBefore);
  });

  it("reports error instead of success when content unfav-only fails or removes zero items", async () => {
    const withFav = {
      ...DELETABLE_RESPONSE,
      groups: [
        {
          ...DELETABLE_RESPONSE.groups[0],
          items: [
            { ...DELETABLE_RESPONSE.groups[0].items[0], favorited: true },
            { ...DELETABLE_RESPONSE.groups[0].items[1], favorited: true },
          ],
        },
      ],
    };
    vi.mocked(fetchCrossGidDuplicates).mockResolvedValue(withFav);
    vi.mocked(removeFavorites).mockResolvedValueOnce({
      cloud_ok: false,
      successful_gids: [],
      cloud_failed: [9001],
    });

    const { wrapper } = await mountCrossGid();
    const ui = useUiStore();

    await wrapper.get('[data-testid="dedup-unfav-9001"]').trigger("click");
    await flushPromises();
    document
      .querySelector<HTMLButtonElement>('[data-testid="dupxgid-content-unfav-dialog"] [data-testid="confirm-accept"]')
      ?.click();
    await flushPromises();

    expect(ui.toasts.some((toast) => toast.kind === "success")).toBe(false);
    expect(ui.toasts.some((toast) => toast.kind === "error" && toast.text.includes("移出失败"))).toBe(true);

    expect(
      describeContentUnfavOutcome({ cloud_ok: true, successful_gids: [] }, 1, i18n.global.t).kind,
    ).toBe("error");
    const partial = describeContentUnfavOutcome(
      { cloud_ok: false, successful_gids: [9001], cloud_failed: [9002] },
      2,
      i18n.global.t,
    );
    expect(partial.kind).toBe("error");
    expect(partial.message).toContain("部分移出失败");
    expect(partial.message).toContain("1");
  });

  it("jumps back to the last valid page when current page becomes empty while total_groups > 0", async () => {
    vi.mocked(fetchCrossGidDuplicates)
      .mockResolvedValueOnce({
        engine: "content",
        ready: true,
        stale: false,
        count: 0,
        total_groups: 50,
        page: 2,
        page_size: 50,
        counts: { deletable: 0, version: 0, review: 50 },
        groups: [],
      })
      .mockResolvedValueOnce({
        engine: "content",
        ready: true,
        stale: false,
        count: 1,
        total_groups: 50,
        page: 1,
        page_size: 50,
        counts: { deletable: 0, version: 0, review: 50 },
        groups: [
          {
            id: null,
            key: "review:81001:81002",
            status: "open",
            tier: "review",
            kind: "title",
            links: [{ gid_a: 81001, gid_b: 81002, tier: "review", kind: "title" }],
            items: [
              { gid: 81001, gallery_id: 11, title: "Synthetic Pair A", role: "member" },
              { gid: 81002, gallery_id: 12, title: "Synthetic Pair B", role: "member" },
            ],
          },
        ],
      });

    const { wrapper, router } = await mountCrossGid("/duplicates/cross-gid?tier=review&page=2");
    await flushPromises();

    expect(router.currentRoute.value.query.page).toBeUndefined();
    expect(vi.mocked(fetchCrossGidDuplicates)).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[data-testid="dupxgid-item-81001"]').exists()).toBe(true);
  });

  it("reloads list, keeps earlier batch results, and explains unexecuted batches on mid-batch delete_busy", async () => {
    vi.mocked(fetchCrossGidDuplicates).mockResolvedValue(DELETABLE_RESPONSE);
    vi.mocked(executeDedupDeletes).mockResolvedValue({
      results: [
        { gid: 9002, keeper_gid: 9001, status: "deleted", reason: null },
        { gid: 9003, keeper_gid: 9001, status: "rejected", reason: "same_file" },
      ],
      targets: [
        target(9002, 9001, 1.5 * GiB),
        target(9003, 9001, 1.5 * GiB),
        target(9004, 9005, 1.5 * GiB),
      ],
      deleted: 1,
      rejected: 1,
      failed: 0,
      removeFavorite: false,
      batchesSent: 2,
      batchesTotal: 2,
      skippedCount: 1,
      timedOut: false,
      deleteBusy: true,
      errorMessage: "",
    });

    const { wrapper } = await mountCrossGid();
    const loadsBefore = vi.mocked(fetchCrossGidDuplicates).mock.calls.length;

    await wrapper.get('[data-testid="dedup-delete-9002"]').trigger("click");
    await flushPromises();
    document
      .querySelector<HTMLButtonElement>('[data-testid="dupxgid-content-delete-dialog"] [data-testid="confirm-accept"]')
      ?.click();
    await flushPromises();

    expect(vi.mocked(fetchCrossGidDuplicates).mock.calls.length).toBeGreaterThan(loadsBefore);
    const resultDialog = document.querySelector('[data-testid="dupxgid-content-delete-result"]');
    expect(resultDialog).not.toBeNull();
    expect(resultDialog?.querySelector('[data-testid="dedup-result-item-9002"]')).not.toBeNull();
    expect(resultDialog?.querySelector('[data-testid="dedup-result-item-9003"]')).not.toBeNull();
    const stopped = resultDialog?.querySelector('[data-testid="dedup-result-stopped"]');
    expect(stopped?.textContent).toContain("后面的批次没有执行");
    expect(stopped?.textContent).toContain("1 项");
  });
});

describe("FavoriteDuplicatesView content-engine unfav-only", () => {
  let activeWrapper: ReturnType<typeof mount> | null = null;

  beforeEach(() => {
    vi.mocked(fetchFavoriteDuplicatesStatus).mockReset();
    vi.mocked(removeFavorites).mockReset();
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    activeWrapper?.unmount();
    activeWrapper = null;
    document.body.innerHTML = "";
  });

  it("removes a cloud-only review pair member from favorites without deleting local files", async () => {
    vi.mocked(fetchFavoriteDuplicatesStatus).mockResolvedValue({
      engine: "content",
      running: false,
      done: 0,
      total: 0,
      stale: false,
      total_groups: 1,
      page: 1,
      page_size: 50,
      counts: { deletable: 0, version: 0, review: 1 },
      groups: [
        {
          id: null,
          key: "review:65001:65002",
          status: "open",
          tier: "review",
          kind: "title",
          links: [{ gid_a: 65001, gid_b: 65002, tier: "review", kind: "title" }],
          items: [
            {
              gid: 65001,
              gallery_id: null,
              title: "Synthetic Cloud Favorite A",
              favorited: true,
              role: "member",
            },
            {
              gid: 65002,
              gallery_id: null,
              title: "Synthetic Cloud Favorite B",
              favorited: true,
              role: "member",
            },
          ],
        },
      ],
    });
    vi.mocked(removeFavorites).mockResolvedValue({
      cloud_ok: true,
      successful_gids: [65001],
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/duplicates", name: "duplicates", component: Stub },
        { path: "/duplicates/favorites", name: "favorites-manage", component: Stub },
        { path: "/duplicates/cross-gid", name: "duplicates-cross-gid", component: Stub },
        { path: "/favorites/ignored", name: "favorites-ignored", component: Stub },
        { path: "/recycle", name: "recycle", component: Stub },
        { path: "/integrity", name: "integrity", component: Stub },
        { path: "/archive", name: "archive", component: Stub },
      ],
    });
    await router.push("/duplicates/favorites?tier=review");
    await router.isReady();
    const pinia = createPinia();
    activeWrapper = mount(FavoriteDuplicatesView, {
      attachTo: document.body,
      global: { plugins: [pinia, router, i18n] },
    });
    await flushPromises();

    await activeWrapper.get('[data-testid="dedup-unfav-65001"]').trigger("click");
    await flushPromises();
    const dialog = document.querySelector('[data-testid="dupfav-content-unfav-dialog"]');
    expect(dialog?.textContent).toContain("本地文件会保留");
    const loadsBefore = vi.mocked(fetchFavoriteDuplicatesStatus).mock.calls.length;
    dialog?.querySelector<HTMLButtonElement>('[data-testid="confirm-accept"]')?.click();
    await flushPromises();

    expect(removeFavorites).toHaveBeenCalledWith([65001], false);
    expect(vi.mocked(fetchFavoriteDuplicatesStatus).mock.calls.length).toBeGreaterThan(loadsBefore);
  });
});

describe("DedupEnginePanel plain-language status", () => {
  beforeEach(() => {
    vi.mocked(fetchDedupEngine).mockReset();
    i18n.global.locale.value = "zh";
  });

  it("renders backfill progress, plain-language blockers, and skipped authors", async () => {
    vi.mocked(fetchDedupEngine).mockResolvedValue({
      engine: "title",
      saved_engine: "title",
      fallback_reasons: [],
      worker_enabled: true,
      ready: false,
      blockers: ["fingerprints_missing", "verify_missing"],
      progress: {
        galleries: 1000,
        fingerprints: 750,
        fingerprints_stale: 10,
        links_stale: 25,
        errors: 2,
        errors_retrying: 1,
        look_complete: 720,
        running: true,
      },
      nomination: {
        author_block_limit: 1000,
        skipped_galleries: 1200,
        skipped_authors: [{ author: "synthetic_collective", galleries: 1200 }],
      },
      verify: {
        status: "none",
        completed_at: null,
        deletable_checked: 0,
        deletable_failed: 0,
        dismissed_groups: 0,
        dismissed_pairs_missing: 0,
        links: { deletable: 0, version: 0, review: 0 },
        by_kind: {},
      },
      imported: true,
      worker: {
        alive: true,
        failures: 0,
        last_error: null,
        retry_at: null,
      },
    });

    const wrapper = mount(DedupEnginePanel, {
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    expect(wrapper.get('[data-testid="dedup-engine-progress"]').text()).toContain("已完成 750 / 1000 本");
    expect(wrapper.get('[data-testid="dedup-blocker-fingerprints_missing"]').text()).toContain(
      "页面比对数据",
    );
    expect(wrapper.get('[data-testid="dedup-blocker-verify_missing"]').text()).toContain(
      "切换前核对",
    );
    expect(wrapper.get('[data-testid="dedup-engine-skipped-authors"]').text()).toContain(
      "可能漏掉一部分重复",
    );
    expect(wrapper.get('[data-testid="dedup-engine-skipped-authors"]').text()).toContain(
      "synthetic_collective",
    );
    expect(wrapper.find('[data-testid="dedup-worker-crash"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="dedup-engine-fallback"]').exists()).toBe(false);
  });

  it("renders a one-sentence worker crash notice and derives switch readiness from blockers", async () => {
    vi.mocked(fetchDedupEngine).mockResolvedValue({
      engine: "title",
      saved_engine: "title",
      fallback_reasons: [],
      worker_enabled: true,
      ready: true,
      blockers: ["verify_missing"],
      progress: {
        galleries: 200,
        fingerprints: 200,
        fingerprints_stale: 0,
        links_stale: 0,
        errors: 0,
        errors_retrying: 0,
        look_complete: 200,
        running: false,
      },
      nomination: {
        author_block_limit: 1000,
        skipped_galleries: 0,
        skipped_authors: [],
      },
      verify: {
        status: "none",
        completed_at: null,
        deletable_checked: 0,
        deletable_failed: 0,
        dismissed_groups: 0,
        dismissed_pairs_missing: 0,
        links: { deletable: 0, version: 0, review: 0 },
        by_kind: {},
      },
      imported: true,
      worker: {
        alive: false,
        failures: 3,
        last_error: "exit code 1",
        retry_at: "2030-01-02T03:04:05Z",
      },
    });

    const wrapper = mount(DedupEnginePanel, {
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    expect(wrapper.get('[data-testid="dedup-engine-worker"]').text()).toContain("异常退出");
    const crash = wrapper.get('[data-testid="dedup-worker-crash"]').text();
    expect(crash).toContain("3 次");
    expect(crash).toContain("exit code 1");
    expect(crash).toContain("自动重启");
    // Even though ready=true, blockers is non-empty so switch readiness must stay false
    expect(wrapper.get('[data-testid="dedup-engine-ready"]').text()).toContain("暂不能切换");
    expect(wrapper.find('[data-testid="dedup-engine-fallback"]').exists()).toBe(false);
  });

  it("renders a one-sentence fallback notice in zh and en only when saved content engine fell back to title", async () => {
    vi.mocked(fetchDedupEngine).mockResolvedValue({
      engine: "title",
      saved_engine: "content",
      fallback_reasons: ["relations_missing", "never_verified"],
      worker_enabled: true,
      ready: false,
      blockers: ["fingerprints_missing", "verify_missing"],
      progress: {
        galleries: 200,
        fingerprints: 0,
        fingerprints_stale: 0,
        links_stale: 0,
        errors: 0,
        errors_retrying: 0,
        look_complete: 0,
        running: false,
      },
      nomination: {
        author_block_limit: 1000,
        skipped_galleries: 0,
        skipped_authors: [],
      },
      verify: {
        status: "none",
        completed_at: null,
        deletable_checked: 0,
        deletable_failed: 0,
        dismissed_groups: 0,
        dismissed_pairs_missing: 0,
        links: { deletable: 0, version: 0, review: 0 },
        by_kind: {},
      },
      imported: true,
      worker: {
        alive: true,
        failures: 0,
        last_error: null,
        retry_at: null,
      },
    });

    const wrapper = mount(DedupEnginePanel, {
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    const zhNotice = wrapper.get('[data-testid="dedup-engine-fallback"]').text();
    expect(zhNotice).toContain("旧版标题方式");
    expect(zhNotice).toContain("还没有算过页面重复关系");
    expect(zhNotice).toContain("还没有通过过切换前核对");
    expect(zhNotice).toContain("重启后端");
    expect(zhNotice).toContain("重新保存");

    i18n.global.locale.value = "en";
    await nextTick();
    const enNotice = wrapper.get('[data-testid="dedup-engine-fallback"]').text();
    expect(enNotice).toContain("title matching (legacy)");
    expect(enNotice).toContain("page duplicate relations have not been computed yet");
    expect(enNotice).toContain("pre-switch verification has never passed");
    expect(enNotice).toContain("restart the backend");
    expect(enNotice).toContain("re-save");
    wrapper.unmount();
  });
});

describe("DuplicatesView same_file 409 handling", () => {
  const SAME_GID_GROUP = {
    gid: 77001,
    status: "open",
    policy: "keep_first",
    winner_path: "/library/synthetic-keeper.cbz",
    suggestion: {
      keep_path: "/library/synthetic-keeper.cbz",
      redundant_paths: ["/library/synthetic-symlink.cbz"],
      reason: "identical",
    },
    copies: [
      {
        path: "/library/synthetic-keeper.cbz",
        key: "copy-keeper",
        gallery_id: 701,
        storage_type: "cbz",
        title: "Synthetic Same-GID Keeper",
        display_title: "Synthetic Same-GID Keeper",
        page_count: 30,
        file_size: 120 * 1024 * 1024,
        is_current: true,
      },
      {
        path: "/library/synthetic-symlink.cbz",
        key: "copy-symlink",
        gallery_id: null,
        storage_type: "cbz",
        title: "Synthetic Same-GID Symlink Copy",
        display_title: "Synthetic Same-GID Symlink Copy",
        page_count: 30,
        file_size: 120 * 1024 * 1024,
        is_current: false,
      },
    ],
  };

  let activeWrapper: ReturnType<typeof mount> | null = null;

  async function mountDuplicates() {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/duplicates", name: "duplicates", component: Stub },
        { path: "/duplicates/favorites", name: "favorites-manage", component: Stub },
        { path: "/duplicates/cross-gid", name: "duplicates-cross-gid", component: Stub },
        { path: "/recycle", name: "recycle", component: Stub },
        { path: "/integrity", name: "integrity", component: Stub },
        { path: "/archive", name: "archive", component: Stub },
        { path: "/gallery/:id", name: "gallery", component: Stub },
      ],
    });
    await router.push("/duplicates");
    await router.isReady();
    const pinia = createPinia();
    const wrapper = mount(DuplicatesView, {
      attachTo: document.body,
      global: { plugins: [pinia, router, i18n] },
    });
    activeWrapper = wrapper;
    await flushPromises();
    return wrapper;
  }

  beforeEach(() => {
    vi.mocked(fetchLibraryDuplicates).mockReset();
    vi.mocked(resolveLibraryDuplicate).mockReset();
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    activeWrapper?.unmount();
    activeWrapper = null;
    document.body.innerHTML = "";
  });

  it("shows same_file reason and paths without a force-delete action and keeps the list intact", async () => {
    vi.mocked(fetchLibraryDuplicates).mockResolvedValue({
      groups: [SAME_GID_GROUP],
      count: 1,
    });
    vi.mocked(resolveLibraryDuplicate).mockRejectedValue(
      new ApiError("Deleting these could harm the copy to keep", {
        status: 409,
        detail: {
          code: "same_file",
          message: "Deleting these could harm the copy to keep",
          copies: [{ path: "/library/synthetic-symlink.cbz" }],
        },
      }),
    );

    const wrapper = await mountDuplicates();
    expect(wrapper.find('[data-testid="duplicates-group-77001"]').exists()).toBe(true);

    await wrapper.get('[data-testid="duplicates-keep-delete-copy-keeper"]').trigger("click");
    await flushPromises();
    document.querySelector<HTMLButtonElement>('[data-testid="confirm-accept"]')?.click();
    await flushPromises();

    const sameFileDialog = document.querySelector('[data-testid="duplicates-same-file-dialog"]');
    expect(sameFileDialog).not.toBeNull();
    expect(sameFileDialog?.textContent).toContain("软链、硬链接或目录嵌套");
    expect(
      sameFileDialog?.querySelector('[data-testid="duplicates-same-file-paths"]')?.textContent,
    ).toContain("/library/synthetic-symlink.cbz");
    // Must NOT offer "仍要删除" / force confirm button
    expect(sameFileDialog?.querySelector('[data-testid="confirm-accept"]')).toBeNull();
    expect(sameFileDialog?.textContent).not.toContain("仍要删除");
    expect(document.querySelector('[data-testid="duplicates-not-contained-dialog"]')).toBeNull();

    // List stays intact, not treated as deleted
    expect(wrapper.find('[data-testid="duplicates-group-77001"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="duplicates-copy-copy-keeper"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="duplicates-copy-copy-symlink"]').exists()).toBe(true);

    // English copy uses the existing English same_file reason
    i18n.global.locale.value = "en";
    await nextTick();
    await flushPromises();
    expect(sameFileDialog?.textContent).toContain("symlink, hardlink, or nested directory");
    expect(sameFileDialog?.textContent).not.toContain("Delete anyway");
  });

  it("reloads list with uncertain-outcome info toast and does not auto-retry on resolve timeout", async () => {
    vi.mocked(fetchLibraryDuplicates).mockResolvedValue({
      groups: [SAME_GID_GROUP],
      count: 1,
    });
    vi.mocked(resolveLibraryDuplicate).mockRejectedValue(
      new ApiError("Request timed out after 110000ms", { code: "timeout" }),
    );

    const wrapper = await mountDuplicates();
    const ui = useUiStore();
    const loadsBefore = vi.mocked(fetchLibraryDuplicates).mock.calls.length;

    await wrapper.get('[data-testid="duplicates-keep-delete-copy-keeper"]').trigger("click");
    await flushPromises();
    document.querySelector<HTMLButtonElement>('[data-testid="confirm-accept"]')?.click();
    await flushPromises();

    expect(resolveLibraryDuplicate).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetchLibraryDuplicates).mock.calls.length).toBeGreaterThan(loadsBefore);
    expect(ui.toasts.some((toast) => toast.kind === "info" && toast.text.includes("结果还不确定"))).toBe(true);
    expect(ui.toasts.some((toast) => toast.kind === "error")).toBe(false);
  });
});
