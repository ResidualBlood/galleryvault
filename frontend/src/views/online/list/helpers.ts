import {
  formatEhTagQuery,
  sortTagsForInline,
  tagLabel,
  tagNamespace,
  type TagLike,
} from "@/components/tags/tag-utils";
import type { TableColumn } from "@/components/gallery/table-columns";
import type { OnlineSearchItem } from "@/api/eh";
import { isWallClockDateText, parseWallClockDate } from "@/utils/wallClock";

export function splitEhQuery(query: string | null | undefined): string[] {
  const text = typeof query === "string" ? query : "";
  const out: string[] = [];
  let buffer = "";
  let quoted = false;
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    if (char === '"') {
      quoted = !quoted;
      buffer += char;
      continue;
    }
    if (!quoted && /\s/.test(char)) {
      if (buffer.trim()) out.push(buffer.trim());
      buffer = "";
      continue;
    }
    buffer += char;
  }
  if (buffer.trim()) out.push(buffer.trim());
  return out;
}

export function appendEhTagQuery(
  current: string | null | undefined,
  tag: TagLike,
): string {
  const token = formatEhTagQuery(tag.namespace, tag.name);
  const tokens = splitEhQuery(current);
  const normalized = token.toLowerCase();
  if (tokens.some((entry) => entry.toLowerCase() === normalized)) {
    return tokens.join(" ");
  }
  return [...tokens, token].join(" ");
}

const UPLOADER_TOKEN = /^"?uploader:/i;

export function readUploader(query: string | null | undefined): string {
  const token = splitEhQuery(query).find((entry) => UPLOADER_TOKEN.test(entry));
  if (!token) return "";
  return token.replace(/"/g, "").slice("uploader:".length).replace(/\$$/, "").trim();
}

export function withUploader(query: string | null | undefined, name: string): string {
  const tokens = splitEhQuery(query).filter((entry) => !UPLOADER_TOKEN.test(entry));
  const clean = name.replace(/"/g, "").trim();
  if (clean) tokens.push(/\s/.test(clean) ? `uploader:"${clean}"` : `uploader:${clean}`);
  return tokens.join(" ");
}

export function languageTag(tags: readonly TagLike[] | null | undefined): TagLike | null {
  if (!Array.isArray(tags)) return null;
  return tags.find((tag) => tagNamespace(tag) === "language") ?? null;
}

export function languageLabel(
  tags: readonly TagLike[] | null | undefined,
  locale: string,
): string {
  const tag = languageTag(tags);
  if (!tag) return "";
  return tagLabel(tag, locale);
}

export function inlineTags(tags: readonly TagLike[] | null | undefined): TagLike[] {
  if (!Array.isArray(tags)) return [];
  return sortTagsForInline(tags);
}

export function normalizePosted(
  value: string | number | null | undefined,
): string | null {
  if (value === null || value === undefined || value === "") return null;
  let date: Date;
  if (typeof value === "number") {
    if (!Number.isFinite(value) || value <= 0) return null;
    date = new Date(value * 1000);
  } else {
    const trimmed = value.trim();
    if (!trimmed) return null;
    if (isWallClockDateText(trimmed)) {
      const wall = parseWallClockDate(trimmed, { minYear: 1971 });
      return wall ? wall.normalized : null;
    }
    if (/^\d+$/.test(trimmed)) {
      const seconds = Number(trimmed);
      if (!Number.isFinite(seconds) || seconds <= 0) return null;
      date = new Date(seconds * 1000);
    } else {
      date = new Date(trimmed);
    }
  }
  if (Number.isNaN(date.getTime()) || date.getUTCFullYear() <= 1970) return null;
  return date.toISOString();
}

function column(key: string, labelKey: string, extra: Partial<TableColumn> = {}): TableColumn {
  return { key, labelKey, align: "start", priority: 50, ...extra };
}

export const ONLINE_TABLE_COLUMNS: readonly TableColumn[] = [
  column("selection", "select", { width: 40, align: "center", priority: 100 }),
  column("title", "title", {
    minWidth: 180,
    flex: 1,
    priority: 100,
    pinned: true,
  }),
  column("category", "category", { width: 96, hideBelow: 640, priority: 30 }),
  column("tags", "tags", { minWidth: 240, flex: 1, hideBelow: 720, priority: 20 }),
  column("pages", "pages", { width: 64, align: "end", priority: 70 }),
  column("rating", "rating", { width: 72, align: "end", hideBelow: 720, priority: 40 }),
  column("posted", "posted", { width: 100, align: "end", hideBelow: 900, priority: 20 }),
  column("status", "status", { width: 72, align: "center", hideBelow: 720, priority: 50 }),
];

export interface OnlineCardState {
  favorite: boolean;
  favorite_category: number | null;
  in_library: boolean;
  download_status: string | null;
}

export function withoutLanguageTags<T extends TagLike>(tags: readonly T[]): T[] {
  return tags.filter((tag) => tagNamespace(tag) !== "language");
}

export function hasSearchTags(item: OnlineSearchItem): boolean {
  return Array.isArray(item.tags) && item.tags.length > 0;
}
