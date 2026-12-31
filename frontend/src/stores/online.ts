import { computed, ref } from "vue";
import { defineStore } from "pinia";
import {
  ONLINE_LIST_TYPES,
  ONLINE_TOPLIST_VALUES,
  mapOnlineState,
  searchOnline,
  supportsSearchExtras,
  type OnlineListType,
  type OnlineSearchItem,
  type OnlineState,
} from "@/api/eh";
import {
  dateInRange,
  isDateText,
  isPageBound,
  normalizePageBound,
  pageRangeProblem,
  postedDay,
  todayUtc,
} from "./online-range";
import { useDownloadsStore } from "./downloads";

export const ONLINE_DEFAULTS_KEY = "gv_online_defaults";
export const ONLINE_AUTO_LOAD_KEY = "gv_online_auto_load";
export const RANGE_RUN_LIMIT = 10;
export const RANGE_INTERVAL_MS = 3000;

export function readOnlineAutoLoad(): boolean {
  try {
    return localStorage.getItem(ONLINE_AUTO_LOAD_KEY) !== "0";
  } catch {
    return true;
  }
}

export function writeOnlineAutoLoad(value: boolean): void {
  try {
    localStorage.setItem(ONLINE_AUTO_LOAD_KEY, value ? "1" : "0");
  } catch {
    /* storage may be blocked; the default stays automatic */
  }
}

export const ONLINE_CATEGORIES = [
  "doujinshi",
  "manga",
  "artistcg",
  "gamecg",
  "western",
  "non-h",
  "image_set",
  "cosplay",
  "asianporn",
  "misc",
] as const;

export type OnlineCategory = (typeof ONLINE_CATEGORIES)[number];

export const ONLINE_CATEGORY_BITS: Record<OnlineCategory, number> = {
  doujinshi: 1,
  manga: 2,
  artistcg: 4,
  gamecg: 8,
  western: 16,
  "non-h": 32,
  image_set: 64,
  cosplay: 128,
  asianporn: 256,
  misc: 512,
};

export const ONLINE_CATEGORY_ALL = 1023;

export interface OnlineFilters {
  q: string;
  category: number;
  min_rating: number | null;
  list: OnlineListType;
  tl: number;
  min_pages: number | null;
  max_pages: number | null;
  from: string;
  to: string;
}

export const DEFAULT_ONLINE_FILTERS: OnlineFilters = {
  q: "",
  category: 0,
  min_rating: null,
  list: "search",
  tl: 15,
  min_pages: null,
  max_pages: null,
  from: "",
  to: "",
};

export const FILTER_QUERY_KEYS = [
  "q",
  "category",
  "min_rating",
  "list",
  "tl",
  "min_pages",
  "max_pages",
  "from",
  "to",
] as const;
type FilterKey = (typeof FILTER_QUERY_KEYS)[number];

function clampMask(value: unknown): number {
  const parsed = typeof value === "number" ? value : Number.parseInt(String(value ?? ""), 10);
  if (!Number.isFinite(parsed)) return 0;
  return Math.max(0, Math.min(ONLINE_CATEGORY_ALL, Math.trunc(parsed)));
}

function normalizeRating(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = typeof value === "number" ? value : Number.parseFloat(String(value));
  if (!Number.isFinite(parsed) || parsed <= 0) return null;
  return Math.max(0, Math.min(5, parsed));
}

function normalizeList(value: unknown): OnlineListType {
  const list = typeof value === "string" ? value.trim().toLowerCase() : "";
  return (ONLINE_LIST_TYPES as readonly string[]).includes(list)
    ? (list as OnlineListType)
    : "search";
}

function normalizeTl(value: unknown, list: OnlineListType): number {
  if (list !== "toplist") return 15;
  const parsed = typeof value === "number" ? value : Number.parseInt(String(value ?? ""), 10);
  return (ONLINE_TOPLIST_VALUES as readonly number[]).includes(parsed) ? parsed : 15;
}

export function enabledCategories(mask: number): OnlineCategory[] {
  const safe = clampMask(mask);
  return ONLINE_CATEGORIES.filter((name) => (safe & ONLINE_CATEGORY_BITS[name]) === 0);
}

export function maskFromEnabled(names: readonly string[]): number {
  const enabled = new Set(names);
  const anyOn = ONLINE_CATEGORIES.some((name) => enabled.has(name));
  const allOn = ONLINE_CATEGORIES.every((name) => enabled.has(name));
  if (!anyOn || allOn) return 0;
  let disabled = 0;
  for (const name of ONLINE_CATEGORIES) {
    if (!enabled.has(name)) disabled |= ONLINE_CATEGORY_BITS[name];
  }
  return disabled;
}

export function toggleCategory(mask: number, name: OnlineCategory): number {
  const enabled = new Set(enabledCategories(mask));
  if (enabled.has(name)) enabled.delete(name);
  else enabled.add(name);
  return maskFromEnabled([...enabled]);
}

export function normalizeFilters(input: Partial<OnlineFilters> = {}): OnlineFilters {
  const list = normalizeList(input.list);
  return {
    q: typeof input.q === "string" ? input.q.trim() : "",
    category: clampMask(input.category),
    min_rating: normalizeRating(input.min_rating),
    list,
    tl: normalizeTl(input.tl, list),
    min_pages: normalizePageBound(input.min_pages),
    max_pages: normalizePageBound(input.max_pages),
    from: isDateText(input.from) ? input.from : "",
    to: isDateText(input.to) ? input.to : "",
  };
}

export function parseFiltersFromQuery(
  query: Record<string, unknown> | URLSearchParams,
): Partial<OnlineFilters> {
  const get = (key: FilterKey): unknown => {
    if (query instanceof URLSearchParams) return query.get(key) ?? undefined;
    const value = query[key];
    return Array.isArray(value) ? value[value.length - 1] : value;
  };
  const out: Partial<OnlineFilters> = {};
  const q = get("q");
  if (typeof q === "string") out.q = q;
  const category = get("category");
  if (category !== undefined && category !== null && category !== "") {
    out.category = clampMask(category);
  }
  const minRating = get("min_rating");
  if (minRating !== undefined && minRating !== null && minRating !== "") {
    out.min_rating = normalizeRating(minRating);
  }
  const list = get("list");
  if (typeof list === "string" && list) out.list = normalizeList(list);
  const tl = get("tl");
  if (tl !== undefined && tl !== null && tl !== "") {
    const parsed = Number.parseInt(String(tl), 10);
    if (Number.isFinite(parsed)) out.tl = parsed;
  }
  const minPages = normalizePageBound(get("min_pages"));
  if (minPages !== null) out.min_pages = minPages;
  const maxPages = normalizePageBound(get("max_pages"));
  if (maxPages !== null) out.max_pages = maxPages;
  const from = get("from");
  if (isDateText(from)) out.from = from;
  const to = get("to");
  if (isDateText(to)) out.to = to;
  return out;
}

export function hasFilterQuery(query: Record<string, unknown> | URLSearchParams): boolean {
  return FILTER_QUERY_KEYS.some((key) => {
    if (query instanceof URLSearchParams) return query.has(key);
    return query[key] !== undefined && query[key] !== null && query[key] !== "";
  });
}

export function filtersToQuery(filters: OnlineFilters): Record<string, string> {
  const normalized = normalizeFilters(filters);
  const out: Record<string, string> = {};
  if (normalized.q) out.q = normalized.q;
  if (normalized.category > 0) out.category = String(normalized.category);
  if (normalized.min_rating !== null) out.min_rating = String(normalized.min_rating);
  if (normalized.list !== "search") out.list = normalized.list;
  if (normalized.list === "toplist") out.tl = String(normalized.tl);
  if (normalized.min_pages !== null) out.min_pages = String(normalized.min_pages);
  if (normalized.max_pages !== null) out.max_pages = String(normalized.max_pages);
  if (normalized.from) out.from = normalized.from;
  if (normalized.to) out.to = normalized.to;
  return out;
}

export function filtersKey(filters: OnlineFilters): string {
  return JSON.stringify(normalizeFilters(filters));
}

function readDefaults(): OnlineFilters | null {
  if (typeof localStorage === "undefined") return null;
  try {
    const raw = localStorage.getItem(ONLINE_DEFAULTS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<OnlineFilters> | null;
    if (!parsed || typeof parsed !== "object") return null;
    return normalizeFilters(parsed);
  } catch {
    return null;
  }
}

export function loadOnlineDefaults(): OnlineFilters {
  return readDefaults() ?? { ...DEFAULT_ONLINE_FILTERS };
}

export function saveOnlineDefaults(filters: OnlineFilters): void {
  if (typeof localStorage === "undefined") return;
  try {
    const stored = { ...normalizeFilters(filters), from: "", to: "" };
    if (!isPageBound(stored.min_pages)) stored.min_pages = null;
    if (!isPageBound(stored.max_pages)) stored.max_pages = null;
    localStorage.setItem(ONLINE_DEFAULTS_KEY, JSON.stringify(stored));
  } catch {
    /* storage may be blocked; the in-memory filters still drive this session */
  }
}

export function mergeDownloadBadge(
  status: string | null | undefined,
): { tone: "primary" | "neutral" | "error"; key: "downloading" | "queued" | "failed" } | null {
  switch ((status ?? "").toLowerCase()) {
    case "downloading":
      return { tone: "primary", key: "downloading" };
    case "pending":
    case "queued":
      return { tone: "neutral", key: "queued" };
    case "failed":
    case "error":
      return { tone: "error", key: "failed" };
    default:
      return null;
  }
}

export type OnlinePageDirection = "next" | "prev";

export interface OnlineCursorState {
  cursor?: string | null;
  direction?: OnlinePageDirection;
  jump?: string | null;
  seek?: string | null;
}

interface CacheEntry {
  items: OnlineSearchItem[];
  state: OnlineState;
  nextCursor: string | null;
  prevCursor: string | null;
  cursor: string | null;
  direction: OnlinePageDirection;
  jump: string | null;
  seek: string | null;
  scrollY: number;
  rangeDone: RangeDone | null;
  seeked: boolean;
  runRequests: number;
  totalRequests: number;
}

export type RangeDone = "reached" | "end" | "nodate";

const listCache = new Map<string, CacheEntry>();

function mergeUnique(existing: OnlineSearchItem[], incoming: OnlineSearchItem[]): OnlineSearchItem[] {
  const seen = new Set(existing.map((item) => item.gid));
  const merged = [...existing];
  for (const item of incoming) {
    if (!item || seen.has(item.gid)) continue;
    seen.add(item.gid);
    merged.push(item);
  }
  return merged;
}

export interface UncertainDownload {
  status: string | null;
  inLibrary: boolean;
  warned: boolean;
}

export const useOnlineStore = defineStore("online-list", () => {
  const downloads = useDownloadsStore();
  const uncertain = new Map<number, UncertainDownload>();
  const items = ref<OnlineSearchItem[]>([]);
  const state = ref<OnlineState>("ok");
  const nextCursor = ref<string | null>(null);
  const prevCursor = ref<string | null>(null);
  const currentCursor = ref<string | null>(null);
  const currentDirection = ref<OnlinePageDirection>("next");
  const jump = ref<string | null>(null);
  const seek = ref<string | null>(null);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const appendState = ref<OnlineState | null>(null);
  const currentKey = ref("");
  const currentFilters = ref<OnlineFilters>({ ...DEFAULT_ONLINE_FILTERS });

  const listVersion = ref(0);
  const rangeDone = ref<RangeDone | null>(null);
  const seeked = ref(false);
  const runRequests = ref(0);
  const totalRequests = ref(0);
  const running = ref(false);

  let controller: AbortController | null = null;
  let inFlight: AbortController | null = null;
  let requestSeq = 0;
  let lastRequestEnd = 0;
  let failedAppend = false;
  let runToken = 0;

  const initialLoading = computed(() => loading.value && items.value.length === 0);
  const hasMore = computed(() => Boolean(nextCursor.value) && !error.value);
  const hasPrev = computed(() => Boolean(prevCursor.value) && !error.value);

  const rangeActive = computed(() => {
    const filters = currentFilters.value;
    return supportsSearchExtras(filters.list) && Boolean(filters.from || filters.to);
  });
  const problem = computed(() => {
    const filters = currentFilters.value;
    if (!supportsSearchExtras(filters.list)) return null;
    if (filters.from && filters.to && filters.from > filters.to) return "dateOrder" as const;
    return pageRangeProblem(filters.min_pages, filters.max_pages);
  });
  const visibleItems = computed(() => {
    if (!rangeActive.value) return items.value;
    const { from, to } = currentFilters.value;
    return items.value.filter((item) => dateInRange(postedDay(item), from, to));
  });
  const canLoadRange = computed(
    () => rangeActive.value && rangeDone.value === null && Boolean(nextCursor.value) && !error.value,
  );
  const rangeCapped = computed(
    () => canLoadRange.value && runRequests.value >= RANGE_RUN_LIMIT,
  );

  function rangeSnapshot() {
    return {
      rangeDone: rangeDone.value,
      seeked: seeked.value,
      runRequests: runRequests.value,
      totalRequests: totalRequests.value,
    };
  }

  function abortRequest(): void {
    if (controller && controller === inFlight) lastRequestEnd = Date.now();
    controller?.abort();
    controller = null;
  }

  function resetRange(): void {
    runToken += 1;
    rangeDone.value = null;
    seeked.value = false;
    runRequests.value = 0;
    totalRequests.value = 0;
    running.value = false;
  }

  async function waitForInterval(): Promise<void> {
    const delay = lastRequestEnd + RANGE_INTERVAL_MS - Date.now();
    if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
  }

  function trackRange(page: OnlineSearchItem[]): void {
    runRequests.value += 1;
    totalRequests.value += 1;
    const days = page.map(postedDay).filter(Boolean);
    const { from } = currentFilters.value;
    if (page.length && !days.length) rangeDone.value = "nodate";
    else if (from && days.some((day) => day < from)) rangeDone.value = "reached";
    else if (!nextCursor.value) rangeDone.value = "end";
  }

  function remember(): void {
    if (!currentKey.value) return;
    const previous = listCache.get(currentKey.value);
    listCache.set(currentKey.value, {
      items: [...items.value],
      state: state.value,
      nextCursor: nextCursor.value,
      prevCursor: prevCursor.value,
      cursor: currentCursor.value,
      direction: currentDirection.value,
      jump: jump.value,
      seek: seek.value,
      scrollY: previous?.scrollY ?? 0,
      ...rangeSnapshot(),
    });
  }

  interface LoadOptions {
    direction?: OnlinePageDirection;
    jump?: string | null;
    seek?: string | null;
    toRangeEnd?: boolean;
  }

  async function load(
    cursor: string | null,
    append: boolean,
    options: LoadOptions = {},
  ): Promise<boolean> {
    const key = currentKey.value;
    if (!key) return false;
    const seq = ++requestSeq;
    abortRequest();
    const own = new AbortController();
    controller = own;
    loading.value = true;
    error.value = null;
    appendState.value = null;
    failedAppend = false;
    const direction = options.direction ?? "next";
    const jumpValue = options.jump ?? null;
    const seekValue = options.seek ?? null;
    const ranged = rangeActive.value;
    try {
      if (ranged) {
        await waitForInterval();
        if (seq !== requestSeq) return false;
      }
      const filters = currentFilters.value;
      const extras = supportsSearchExtras(filters.list);
      inFlight = own;
      const data = await searchOnline(
        {
          q: filters.q,
          category: filters.category,
          min_rating: filters.min_rating,
          list: filters.list,
          tl: filters.list === "toplist" ? filters.tl : null,
          next: direction === "next" ? cursor : null,
          prev: direction === "prev" ? cursor : null,
          jump: jumpValue,
          seek: seekValue,
          min_pages: extras ? filters.min_pages : null,
          max_pages: extras ? filters.max_pages : null,
        },
        own.signal,
      );
      lastRequestEnd = Date.now();
      if (seq !== requestSeq || key !== currentKey.value) return false;

      const mapped = mapOnlineState(data.state);
      if (append && mapped !== "ok" && mapped !== "empty") {
        failedAppend = true;
        appendState.value = mapped;
        error.value = mapped;
        return false;
      }
      downloads.syncLibrary(data.items);
      if (options.toRangeEnd) seeked.value = true;
      state.value =
        mapped === "ok" && data.items.length === 0 && !append
          ? "empty"
          : mapped === "empty" && append
            ? "ok"
            : mapped;
      items.value = append ? mergeUnique(items.value, data.items) : data.items;
      nextCursor.value = mapped === "ok" ? data.next : null;
      prevCursor.value = mapped === "ok" ? (data.prev ?? null) : null;
      if (!append) {
        currentCursor.value = cursor;
        currentDirection.value = direction;
        jump.value = jumpValue;
        seek.value = seekValue;
        listVersion.value += 1;
      }
      if (ranged && (mapped === "ok" || mapped === "empty")) trackRange(data.items);
      remember();
      return true;
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === "AbortError") return false;
      if (seq !== requestSeq) return false;
      lastRequestEnd = Date.now();
      failedAppend = append;
      error.value = caught instanceof Error ? caught.message : String(caught);
      return false;
    } finally {
      if (inFlight === own) inFlight = null;
      if (seq === requestSeq) loading.value = false;
    }
  }

  function emptyCursorState(): void {
    nextCursor.value = null;
    prevCursor.value = null;
    currentCursor.value = null;
    currentDirection.value = "next";
    jump.value = null;
    seek.value = null;
  }

  function start(filters: OnlineFilters, initial: OnlineCursorState = {}): boolean {
    const normalized = normalizeFilters(filters);
    const key = filtersKey(normalized);
    const cursor = initial.cursor ?? null;
    const direction = initial.direction ?? "next";
    const jumpValue = initial.jump ?? null;
    const seekValue = initial.seek ?? null;
    const samePage =
      currentCursor.value === cursor &&
      currentDirection.value === direction &&
      jump.value === jumpValue &&
      seek.value === seekValue;
    const previousKey = currentKey.value;
    currentFilters.value = normalized;
    if (
      key === currentKey.value &&
      samePage &&
      (items.value.length > 0 || loading.value)
    ) {
      return true;
    }

    if (previousKey && previousKey !== key) resetRange();
    const cached = listCache.get(key);
    currentKey.value = key;
    error.value = null;
    appendState.value = null;
    requestSeq += 1;
    abortRequest();
    listVersion.value += 1;
    if (
      cached &&
      cached.cursor === cursor &&
      cached.direction === direction &&
      cached.jump === jumpValue &&
      cached.seek === seekValue
    ) {
      items.value = [...cached.items];
      state.value = cached.state;
      nextCursor.value = cached.nextCursor;
      prevCursor.value = cached.prevCursor;
      currentCursor.value = cached.cursor;
      currentDirection.value = cached.direction;
      jump.value = cached.jump;
      seek.value = cached.seek;
      rangeDone.value = cached.rangeDone;
      seeked.value = cached.seeked;
      runRequests.value = cached.runRequests;
      totalRequests.value = cached.totalRequests;
      running.value = false;
      loading.value = false;
      return true;
    }
    items.value = [];
    state.value = "ok";
    emptyCursorState();
    resetRange();
    if (problem.value) {
      loading.value = false;
      return false;
    }
    if (rangeActive.value) {
      void startRange();
      return false;
    }
    void load(cursor, false, {
      direction,
      jump: jumpValue,
      seek: seekValue,
    });
    return false;
  }

  async function loadRangePage(): Promise<boolean> {
    if (loading.value || !canLoadRange.value || rangeCapped.value) return false;
    const { to } = currentFilters.value;
    const oldest = items.value.map(postedDay).filter(Boolean).sort()[0];
    const jumpToEnd = !seeked.value && Boolean(to) && to < todayUtc() && Boolean(oldest) && oldest > to;
    return load(nextCursor.value, true, {
      seek: jumpToEnd ? to : null,
      toRangeEnd: jumpToEnd,
    });
  }

  async function runRange(): Promise<void> {
    const token = runToken;
    running.value = true;
    while (token === runToken && readOnlineAutoLoad()) {
      if (!currentFilters.value.from && visibleItems.value.length > 0) break;
      if (!(await loadRangePage())) break;
    }
    if (token === runToken) running.value = false;
  }

  async function startRange(): Promise<void> {
    resetRange();
    if (!(await load(null, false))) return;
    if (readOnlineAutoLoad()) await runRange();
    else if (visibleItems.value.length === 0 && !seeked.value) await seekOnce();
  }

  async function seekOnce(): Promise<void> {
    const { to } = currentFilters.value;
    if (to && to < todayUtc()) await loadRangePage();
  }

  async function continueRange(): Promise<void> {
    if (loading.value || running.value) return;
    runRequests.value = 0;
    if ((await loadRangePage()) && readOnlineAutoLoad()) await runRange();
  }

  function pause(): void {
    if (!rangeActive.value) return;
    requestSeq += 1;
    runToken += 1;
    abortRequest();
    loading.value = false;
    running.value = false;
  }

  async function loadMore(): Promise<boolean> {
    if (loading.value || !nextCursor.value || !currentKey.value || error.value) return false;
    if (rangeActive.value) return loadRangePage();
    return load(nextCursor.value, true);
  }

  async function goNext(): Promise<boolean> {
    if (!nextCursor.value || !currentKey.value || error.value) return false;
    return load(nextCursor.value, false, { direction: "next" });
  }

  async function goPrev(): Promise<boolean> {
    if (!prevCursor.value || !currentKey.value || error.value) return false;
    const direction: OnlinePageDirection =
      currentFilters.value.list === "toplist" ? "next" : "prev";
    return load(prevCursor.value, false, { direction });
  }

  async function goToPage(page: number): Promise<boolean> {
    if (!currentKey.value || error.value) return false;
    if (currentFilters.value.list !== "toplist") return false;
    if (!Number.isInteger(page) || page < 1 || page > 200) return false;
    return load(page > 1 ? String(page - 1) : null, false, { direction: "next" });
  }

  async function jumpDate(value: { jump?: string | null; seek?: string | null }): Promise<boolean> {
    if (!currentKey.value || error.value) return false;
    if (currentFilters.value.list === "toplist") return false;
    const jumpValue = value.jump ?? null;
    const seekValue = value.seek ?? null;
    if (Boolean(jumpValue) === Boolean(seekValue)) return false;
    const cursor = nextCursor.value ?? prevCursor.value;
    if (!cursor) return false;
    return load(cursor, false, {
      direction: nextCursor.value ? "next" : "prev",
      jump: jumpValue,
      seek: seekValue,
    });
  }

  async function retry(): Promise<boolean> {
    if (loading.value || !currentKey.value) return false;
    error.value = null;
    if (failedAppend) {
      if (!rangeActive.value) return load(nextCursor.value, true);
      await continueRange();
      return true;
    }
    if (rangeActive.value) {
      await startRange();
      return true;
    }
    return load(currentCursor.value, false, {
      direction: currentDirection.value,
      jump: jump.value,
      seek: seek.value,
    });
  }

  function saveScroll(scrollY: number): void {
    if (!currentKey.value) return;
    const cached = listCache.get(currentKey.value);
    if (cached) cached.scrollY = Math.max(0, scrollY);
  }

  function savedScroll(): number {
    return listCache.get(currentKey.value)?.scrollY ?? 0;
  }

  function clearCache(): void {
    listCache.clear();
  }

  return {
    items,
    state,
    nextCursor,
    prevCursor,
    currentCursor,
    currentDirection,
    jump,
    seek,
    loading,
    initialLoading,
    error,
    appendState,
    hasMore,
    hasPrev,
    currentKey,
    currentFilters,
    listVersion,
    rangeActive,
    rangeDone,
    rangeCapped,
    canLoadRange,
    running,
    totalRequests,
    visibleItems,
    problem,
    uncertain,
    continueRange,
    pause,
    start,
    loadMore,
    goNext,
    goPrev,
    goToPage,
    jumpDate,
    retry,
    saveScroll,
    savedScroll,
    clearCache,
  };
});
