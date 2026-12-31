import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import { createDownloadBatchEp } from "@/api/downloads";
import { ehSearchEp, ehStatusEp } from "@/api/eh";
import { i18n } from "@/i18n";
import { useOnlineStore } from "@/stores/online";
import OnlineListView from "../OnlineListView.vue";

const requestMock = vi.hoisted(() => vi.fn());

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, request: requestMock };
});

function item(gid: number, extra: Record<string, unknown> = {}) {
  return {
    gid,
    token: `tok${gid}`,
    title: `Gallery ${gid}`,
    category: "manga",
    pages: 30,
    tags: [],
    posted_text: "2026-12-01 10:00",
    uploader: "someone",
    ...extra,
  };
}

const range = (from: number, count: number) =>
  Array.from({ length: count }, (_, index) => item(from + index));

let search: (params: URLSearchParams) => unknown;
let batches: number[][];
let failingBatches: Set<number>;
let statusRows: unknown[];
let wrapper: VueWrapper | null = null;

async function mountView(path = "/online") {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/online", name: "online", component: OnlineListView },
      { path: "/online/g/:gid/:token", name: "online-detail", component: { template: "<div />" } },
    ],
  });
  await router.push(path);
  wrapper = mount(OnlineListView, {
    attachTo: document.body,
    global: { plugins: [router, i18n] },
  });
  await flushPromises();
  return wrapper;
}

async function click(selector: string): Promise<boolean> {
  const element = document.querySelector<HTMLElement>(selector);
  if (!element) return false;
  element.click();
  await flushPromises();
  return true;
}

async function selectAll(): Promise<void> {
  if (!document.querySelector('[data-testid="online-select-all"]')) {
    await click('[data-testid="online-card"] input[type="checkbox"]');
  }
  await click('[data-testid="online-select-all"]');
}

function shownSelectedCount(): number {
  const text = document.querySelector('[data-testid="online-selected-count"] .selection__count');
  return Number(text?.textContent?.match(/\d+/)?.[0] ?? 0);
}

beforeEach(() => {
  setActivePinia(createPinia());
  useOnlineStore().clearCache();
  localStorage.clear();
  batches = [];
  failingBatches = new Set();
  statusRows = [];
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
    top: 5000,
    bottom: 5000,
    left: 0,
    right: 0,
    width: 800,
    height: 0,
    x: 0,
    y: 5000,
    toJSON: () => ({}),
  });
  requestMock.mockReset();
  requestMock.mockImplementation(async (endpoint: { path: string }, options?: { body?: unknown }) => {
    const url = new URL(endpoint.path, "http://test");
    if (url.pathname === ehSearchEp.path) return search(url.searchParams);
    if (url.pathname === createDownloadBatchEp.path) {
      const items = (options?.body as { items: Array<{ gid: number }> }).items;
      batches.push(items.map((entry) => entry.gid));
      if (failingBatches.has(batches.length)) throw new Error("timeout");
      return {
        queued: items.length,
        items: items.map((entry) => ({ gid: entry.gid, status: "queued" })),
      };
    }
    if (url.pathname === ehStatusEp.path) return { items: statusRows };
    return { items: [] };
  });
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = "";
});

describe("selection after the list is replaced", () => {
  it("shows the same number it would submit after paging", async () => {
    search = (params) =>
      params.get("next") === "100"
        ? { state: "ok", items: range(200, 3), next: null, prev: "200" }
        : { state: "ok", items: range(100, 5), next: "100", prev: null };
    await mountView();
    await selectAll();
    expect(shownSelectedCount()).toBe(5);

    await click('[data-testid="online-pager"] [data-pager="next"]');

    expect(shownSelectedCount()).toBe(0);
  });
});

describe("large batch download", () => {
  it("submits at most 25 galleries per request after a confirmation", async () => {
    search = () => ({ state: "ok", items: range(100, 60), next: null, prev: null });
    await mountView();
    await selectAll();

    await click('[data-testid="online-batch-download"]');
    await click('[data-testid="online-batch-download-confirm"]');

    expect(batches.map((batch) => batch.length)).toEqual([25, 25, 10]);
  });
});

describe("batch download failure", () => {
  it("reports counts and retries without resubmitting what the server took", async () => {
    search = () => ({ state: "ok", items: range(100, 60), next: null, prev: null });
    failingBatches = new Set([2]);
    await mountView();
    await selectAll();
    await click('[data-testid="online-batch-download"]');
    await click('[data-testid="online-batch-download-confirm"]');

    const summary = document.querySelector('[data-testid="online-batch-summary"]')?.textContent;
    expect(summary?.match(/\d+/g)).toEqual(["25", "25", "10"]);
    expect(shownSelectedCount()).toBe(35);

    batches = [];
    failingBatches = new Set();
    statusRows = range(125, 20).map(({ gid }) => ({ gid, download_status: "pending" }));
    await click('[data-testid="online-batch-download"]');
    await click('[data-testid="online-batch-download-confirm"]');

    expect(batches).toEqual([range(145, 15).map(({ gid }) => gid)]);
  });
});

describe("select all loaded", () => {
  it("leaves galleries already in the library unselected", async () => {
    search = () => ({
      state: "ok",
      items: [item(1), item(2, { in_library: true }), item(3)],
      next: null,
      prev: null,
    });
    await mountView();

    expect(
      document.querySelector('[data-testid="online-select-all"]')?.textContent,
    ).toContain("2");
    await click('[data-testid="online-select-all"]');

    expect(shownSelectedCount()).toBe(2);
  });
});

describe("manual loading", () => {
  it("requests the next page only from the button", async () => {
    localStorage.setItem("gv_online_auto_load", "0");
    vi.mocked(Element.prototype.getBoundingClientRect).mockRestore();
    const seen: Array<string | null> = [];
    search = (params) => {
      seen.push(params.get("next"));
      return params.get("next")
        ? { state: "ok", items: range(200, 3), next: null }
        : { state: "ok", items: range(100, 3), next: "100" };
    };
    await mountView();
    expect(seen).toEqual([null]);

    await click('[data-testid="grid-load-more"]');

    expect(seen).toEqual([null, "100"]);
    expect(document.querySelector('[data-testid="online-grid"]')?.getAttribute("data-loaded")).toBe("6");
  });
});

describe("lists without search extras", () => {
  it("disables the controls and sends no page or date filter", async () => {
    const queries: URLSearchParams[] = [];
    search = (params) => {
      queries.push(params);
      return { state: "ok", items: range(100, 2), next: null };
    };
    await mountView("/online?list=popular&min_pages=20&from=2020-01-01");

    expect(queries[0].get("min_pages")).toBeNull();
    expect(document.querySelector('[data-testid="online-extra-unsupported"]')).not.toBeNull();
    expect(document.querySelector<HTMLFieldSetElement>(".extra__fields")?.disabled).toBe(true);
    expect(document.querySelectorAll('[data-testid="online-card"]').length).toBeGreaterThan(0);
  });
});

async function submitSelected(): Promise<void> {
  await click('[data-testid="online-batch-download"]');
  await click('[data-testid="online-batch-download-confirm"]');
}

describe("selection after a fully successful batch", () => {
  it("drops every submitted gallery so it cannot be sent twice", async () => {
    search = () => ({ state: "ok", items: range(100, 30), next: null, prev: null });
    await mountView();
    await selectAll();
    await submitSelected();
    await submitSelected();

    expect(shownSelectedCount()).toBe(0);
    expect(batches.map((batch) => batch.length)).toEqual([25, 5]);
  });

  it("does the same when a retry succeeds", async () => {
    search = () => ({ state: "ok", items: range(100, 30), next: null, prev: null });
    failingBatches = new Set([2]);
    await mountView();
    await selectAll();
    await submitSelected();
    expect(shownSelectedCount()).toBe(5);

    failingBatches = new Set();
    await click('[data-testid="online-batch-download"]');

    expect(shownSelectedCount()).toBe(0);
  });
});

describe("abnormal state while appending", () => {
  it("keeps the loaded cards and shows the notice next to a retry", async () => {
    localStorage.setItem("gv_online_auto_load", "0");
    search = (params) =>
      params.get("next")
        ? { state: "banned", items: [], next: null }
        : { state: "ok", items: range(100, 3), next: "100" };
    await mountView();
    await click('[data-testid="grid-load-more"]');

    expect(document.querySelectorAll('[data-testid="online-card"]')).toHaveLength(3);
    expect(document.querySelector('[data-testid="online-state-banned"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="grid-retry"]')).not.toBeNull();
  });
});

describe("page bounds that are not positive integers", () => {
  function searches(): URLSearchParams[] {
    const seen: URLSearchParams[] = [];
    search = (params) => {
      seen.push(params);
      return { state: "ok", items: range(100, 2), next: null };
    };
    return seen;
  }

  const hint = () => document.querySelector('[data-testid="online-extra-error"]');

  it.each(["0", "-5", "1.5"])("flags %s typed into the form and sends nothing", async (value) => {
    const seen = searches();
    await mountView();
    const input = document.querySelector<HTMLInputElement>('[data-testid="online-min-pages"] input')!;
    input.value = value;
    input.dispatchEvent(new Event("input"));
    await flushPromises();
    expect(hint()).not.toBeNull();

    document
      .querySelector('[data-testid="online-extra-filters"]')!
      .dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();
    expect(seen).toHaveLength(1);
  });

  it.each(["min_pages=0", "min_pages=-5", "max_pages=1.5", "min_pages=abc"])(
    "flags %s from the address and sends nothing",
    async (query) => {
      const seen = searches();
      await mountView(`/online?${query}`);

      expect(hint()).not.toBeNull();
      expect(seen).toHaveLength(0);
    },
  );
});
