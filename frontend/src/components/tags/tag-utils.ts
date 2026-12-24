export interface TagLike {
  namespace?: string | null;
  name: string;
  display?: string | null;
}

export type TagTranslator = (key: string) => string;

export interface TagMenuEvent {
  tag: TagLike;
  x: number;
  y: number;
}

export const INLINE_NAMESPACE_ORDER = [
  "female",
  "male",
  "mixed",
  "character",
  "parody",
  "artist",
  "group",
  "cosplayer",
  "other",
] as const;

const INLINE_RANK = new Map<string, number>(
  INLINE_NAMESPACE_ORDER.map((namespace, index) => [namespace, index]),
);

export function tagNamespace(tag: Pick<TagLike, "namespace">): string {
  const value = typeof tag.namespace === "string" ? tag.namespace.trim() : "";
  return value || "misc";
}

export function tagLabel(tag: TagLike, locale: string): string {
  const lang = (locale ?? "").toLowerCase();
  if (lang.startsWith("zh") && tag.display) return tag.display;
  return tag.name;
}

export function tagRawText(tag: TagLike): string {
  const namespace = typeof tag.namespace === "string" ? tag.namespace.trim() : "";
  return namespace ? `${namespace}:${tag.name}` : tag.name;
}

export function tagKey(tag: TagLike): string {
  const namespace = typeof tag.namespace === "string" ? tag.namespace.trim() : "";
  return namespace ? `${namespace}:${tag.name}` : tag.name;
}

export function namespaceLabel(namespace: string | null | undefined, t: TagTranslator): string {
  const value = typeof namespace === "string" ? namespace.trim() : "";
  const key = `gallery.namespaces.${value || "misc"}`;
  const translated = t(key);
  return translated && translated !== key ? translated : value || "misc";
}

function inlineRank(tag: TagLike): number {
  return INLINE_RANK.get(tagNamespace(tag)) ?? INLINE_NAMESPACE_ORDER.length;
}

export function sortTagsForInline<T extends TagLike>(tags: readonly T[]): T[] {
  return tags
    .filter((tag) => tagNamespace(tag) !== "language")
    .map((tag, index) => ({ tag, index, rank: inlineRank(tag) }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map((entry) => entry.tag);
}

export interface LibraryTagQuery {
  tags: string;
  tag_mode: "and";
}

export interface LibraryTagQueryOptions {
  exclude?: boolean;
}

function readCurrentTags(current: unknown): string {
  if (typeof current === "string") return current;
  if (!current || typeof current !== "object") return "";
  const value = (current as { tags?: unknown }).tags;
  if (Array.isArray(value)) return value.join(",");
  return typeof value === "string" ? value : "";
}

function splitFilterTokens(raw: string): string[] {
  return raw
    .split(",")
    .map((token) => token.trim())
    .filter(Boolean);
}

export function libraryTagQuery(
  current: string | { tags?: unknown } | null | undefined,
  tag: TagLike,
  options: LibraryTagQueryOptions = {},
): LibraryTagQuery {
  const token = tagRawText(tag);
  const wanted = options.exclude ? `-${token}` : token;
  const opposite = options.exclude ? token : `-${token}`;
  const tokens = splitFilterTokens(readCurrentTags(current)).filter(
    (existing) => existing !== wanted && existing !== opposite,
  );
  tokens.push(wanted);
  return { tags: tokens.join(","), tag_mode: "and" };
}

export function formatEhTagQuery(
  namespace: string | null | undefined,
  name: string,
): string {
  const ns = typeof namespace === "string" ? namespace.trim() : "";
  let body = typeof name === "string" ? name.trim() : "";

  if (ns && body.toLowerCase().startsWith(`${ns.toLowerCase()}:`)) {
    body = body.slice(ns.length + 1).trim();
  }

  let quoted = false;
  if (body.length >= 2) {
    const first = body[0];
    const last = body[body.length - 1];
    if ((first === '"' && last === '"') || (first === "'" && last === "'")) {
      quoted = true;
      body = body.slice(1, -1).trim();
    }
  }

  if (body.endsWith("$")) body = body.slice(0, -1).trim();

  const needsQuote = quoted || /\s/.test(body);
  const wrapped = needsQuote ? `"${body}$"` : `${body}$`;
  return ns ? `${ns}:${wrapped}` : wrapped;
}
