import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  DEFAULT_ONLINE_FILTERS,
  ONLINE_AUTO_LOAD_KEY,
  useOnlineStore,
  type OnlineFilters,
} from "@/stores/online";
import { pageRangeProblem } from "@/stores/online-range";
import { readUploader, withUploader } from "@/views/online/list/helpers";

const searchMock = vi.hoisted(() => vi.fn());

vi.mock("@/api/eh", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/eh")>();
  return { ...actual, searchOnline: searchMock };
});

let nextGid = 1;
let starts: number[] = [];

function page(days: string[], next: string | null) {
  return {
    state: "ok",
    next,
    prev: null,
    items: days.map((day) => ({
      gid: nextGid++,
      token: "t",
      title: "g",
      category: "manga",
      pages: 20,
      posted_text: `${day} 23:59`,
    })),
  };
}

function filters(extra: Partial<OnlineFilters>): OnlineFilters {
  return { ...DEFAULT_ONLINE_FILTERS, ...extra };
}

function serve(pages: ReturnType<typeof page>[]): void {
  let index = 0;
  searchMock.mockImplementation(async () => {
    starts.push(Date.now());
    return pages[Math.min(index++, pages.length - 1)];
  });
}

const queries = () => searchMock.mock.calls.map((call) => call[0]);

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-06-30T12:00:00Z"));
  setActivePinia(createPinia());
  useOnlineStore().clearCache();
  localStorage.clear();
  searchMock.mockReset();
  nextGid = 1;
  starts = [];
});

afterEach(() => {
  vi.useRealTimers();
});

describe("posted date range", () => {
  it("jumps to the end date, keeps both boundary days and stops before the start", async () => {
    serve([
      page(["2026-06-20"], "10"),
      page(["2026-06-11", "2026-06-10"], "9"),
      page(["2026-06-05", "2026-06-04"], "8"),
    ]);
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-05", to: "2026-06-10" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(queries()[1]).toMatchObject({ next: "10", seek: "2026-06-10" });
    expect(queries()[2]).toMatchObject({ next: "9", seek: null });
    expect(store.visibleItems.map((item) => item.posted_text?.slice(0, 10))).toEqual([
      "2026-06-10",
      "2026-06-05",
    ]);
    expect(store.rangeDone).toBe("reached");
    expect(searchMock).toHaveBeenCalledTimes(3);
    expect(starts[1] - starts[0]).toBeGreaterThanOrEqual(3000);
    expect(starts[2] - starts[1]).toBeGreaterThanOrEqual(3000);
  });

  it("stops after ten requests until asked to continue", async () => {
    let cursor = 100;
    searchMock.mockImplementation(async () => page(["2026-06-29"], String(cursor--)));
    const store = useOnlineStore();
    store.start(filters({ from: "2026-01-01" }));
    await vi.advanceTimersByTimeAsync(120_000);

    expect(searchMock).toHaveBeenCalledTimes(10);
    expect(store.rangeCapped).toBe(true);
    expect(await store.loadMore()).toBe(false);

    void store.continueRange();
    await vi.advanceTimersByTimeAsync(120_000);
    expect(searchMock).toHaveBeenCalledTimes(20);
  });

  it("keeps loading on continue when only the end date is set", async () => {
    let cursor = 100;
    searchMock.mockImplementation(async () => page(["2026-06-29"], String(cursor--)));
    const store = useOnlineStore();
    store.start(filters({ to: "2026-06-30" }));
    await vi.advanceTimersByTimeAsync(10_000);
    for (let index = 0; index < 9; index += 1) {
      void store.loadMore();
      await vi.advanceTimersByTimeAsync(3_000);
    }
    expect(searchMock).toHaveBeenCalledTimes(10);
    expect(store.rangeCapped).toBe(true);

    void store.continueRange();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(searchMock).toHaveBeenCalledTimes(11);
  });

  it("requests one page per click in manual mode", async () => {
    localStorage.setItem(ONLINE_AUTO_LOAD_KEY, "0");
    let cursor = 100;
    searchMock.mockImplementation(async () => page(["2026-06-29"], String(cursor--)));
    const store = useOnlineStore();
    store.start(filters({ from: "2026-01-01" }));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(searchMock).toHaveBeenCalledTimes(1);

    void store.continueRange();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(searchMock).toHaveBeenCalledTimes(2);
  });

  it("drops the old run when the filters change mid-way", async () => {
    let cursor = 100;
    searchMock.mockImplementation(async () => page(["2026-06-29"], String(cursor--)));
    const store = useOnlineStore();
    store.start(filters({ from: "2026-01-01" }));
    await vi.advanceTimersByTimeAsync(4_000);
    store.start(filters({ q: "other" }));
    await vi.advanceTimersByTimeAsync(60_000);

    expect(queries().at(-1)).toMatchObject({ q: "other", next: null });
    expect(searchMock).toHaveBeenCalledTimes(3);
    expect(store.items).toHaveLength(1);
  });

  it("sends nothing when the start is after the end", async () => {
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-10", to: "2026-06-05" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.problem).toBe("dateOrder");
    expect(searchMock).not.toHaveBeenCalled();
  });

  it("ends with nothing visible when no result falls in the range", async () => {
    serve([page(["2026-06-29", "2026-05-01"], "5")]);
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-01", to: "2026-06-15" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.rangeDone).toBe("reached");
    expect(store.visibleItems).toEqual([]);
  });

  it("retries the failed page without losing what was loaded", async () => {
    searchMock
      .mockResolvedValueOnce(page(["2026-06-29"], "7"))
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValue(page(["2026-05-01"], "6"));
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(10_000);
    expect(store.error).toBe("boom");

    void store.retry();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(queries()[2]).toMatchObject({ next: "7" });
    expect(store.visibleItems).toHaveLength(1);
  });
});

describe("search extras", () => {
  it("builds the uploader term, quoting names with spaces", () => {
    expect(withUploader("tag uploader:old", "Two Words")).toBe('tag uploader:"Two Words"');
    expect(withUploader('tag uploader:"Two Words"', "solo")).toBe("tag uploader:solo");
    expect(withUploader('"uploader:Two Words$" tag', "")).toBe("tag");
    expect(readUploader('tag uploader:"Two Words"')).toBe("Two Words");
  });

  it("rejects page ranges the site answers with nothing", () => {
    expect(pageRangeProblem(1001, null)).toBe("minPagesLimit");
    expect(pageRangeProblem(null, 9)).toBe("maxPagesLimit");
    expect(pageRangeProblem(30, 49)).toBe("pagesNarrow");
    expect(pageRangeProblem(90, 110)).toBe("pagesNarrow");
    expect(pageRangeProblem(20, 60)).toBeNull();
  });
});

function abortable(replies: Array<ReturnType<typeof page> | "hang">): void {
  let index = 0;
  searchMock.mockImplementation((_query: unknown, signal: AbortSignal) => {
    starts.push(Date.now());
    const reply = replies[Math.min(index++, replies.length - 1)];
    if (reply !== "hang") return Promise.resolve(reply);
    return new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    });
  });
}

function leave(store: ReturnType<typeof useOnlineStore>): void {
  store.pause();
  store.saveScroll(0);
}

describe("request interval after a cancelled request", () => {
  it("counts a request cancelled by a filter change", async () => {
    abortable(["hang", page(["2026-05-01"], null)]);
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(100);
    store.start(filters({ from: "2026-06-02" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(starts).toHaveLength(2);
    expect(starts[1] - starts[0]).toBeGreaterThanOrEqual(3000);
  });

  it("counts a request cancelled by leaving the page", async () => {
    abortable(["hang", page(["2026-05-01"], null)]);
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(100);
    leave(store);
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(starts).toHaveLength(2);
    expect(starts[1] - starts[0]).toBeGreaterThanOrEqual(3000);
  });
});

describe("leaving and returning", () => {
  it("reloads a first page that never arrived", async () => {
    abortable(["hang", page(["2026-06-10"], null)]);
    const store = useOnlineStore();
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(100);
    leave(store);
    store.start(filters({ from: "2026-06-01" }));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.visibleItems).toHaveLength(1);
  });

  it("still jumps to the end date when the wait for it was interrupted", async () => {
    serve([page(["2026-06-20"], "10"), page(["2026-06-09"], "9")]);
    const store = useOnlineStore();
    const range = filters({ from: "2026-06-05", to: "2026-06-10" });
    store.start(range);
    await vi.advanceTimersByTimeAsync(100);
    leave(store);
    store.start(range);
    void store.continueRange();
    await vi.advanceTimersByTimeAsync(3_000);

    expect(queries()[1]).toMatchObject({ next: "10", seek: "2026-06-10" });
  });
});

describe("abnormal state while appending", () => {
  const blocked = { state: "not_logged_in", next: null, prev: null, items: [] };

  it.each([
    ["date range", { from: "2026-06-01" }],
    ["plain list", {}],
  ])("keeps results and cursor until a manual retry (%s)", async (_name, extra) => {
    searchMock
      .mockResolvedValueOnce(page(["2026-06-29"], "7"))
      .mockResolvedValueOnce(blocked)
      .mockResolvedValue(page(["2026-06-28"], null));
    const store = useOnlineStore();
    store.start(filters(extra));
    await vi.advanceTimersByTimeAsync(100);
    void store.loadMore();
    await vi.advanceTimersByTimeAsync(30_000);

    expect(searchMock).toHaveBeenCalledTimes(2);
    expect(store.items).toHaveLength(1);
    expect(store.state).toBe("ok");
    expect(store.nextCursor).toBe("7");
    expect(store.appendState).toBe("auth");
    expect(store.hasMore).toBe(false);
    expect(store.canLoadRange).toBe(false);

    void store.retry();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(queries()[2]).toMatchObject({ next: "7" });
    expect(store.items).toHaveLength(2);
    expect(store.appendState).toBeNull();
  });
});
