import type { GalleryItem } from "@/api/library";
import type { FavoriteItem } from "@/api/favorites";
import type { GalleryBadge } from "@/components/gallery/BadgeStrip.vue";
import type { SortState, TableColumn } from "@/components/gallery/table-columns";

type Translate = (key: string, named?: Record<string, unknown>) => string;

const CATEGORY_TOKENS: Record<string, string> = {
  doujinshi: "--gv-cat-doujinshi",
  manga: "--gv-cat-manga",
  artistcg: "--gv-cat-artistcg",
  gamecg: "--gv-cat-gamecg",
  western: "--gv-cat-western",
  "non-h": "--gv-cat-nonh",
  nonh: "--gv-cat-nonh",
  image_set: "--gv-cat-imageset",
  imageset: "--gv-cat-imageset",
  cosplay: "--gv-cat-cosplay",
  asianporn: "--gv-cat-asianporn",
  misc: "--gv-cat-misc",
  other: "--gv-cat-other",
  private: "--gv-cat-private",
  deleted: "--gv-cat-other",
};

const CATEGORY_LABELS: Record<string, string> = {
  doujinshi: "catDoujinshi",
  manga: "catManga",
  artistcg: "catArtistcg",
  gamecg: "catGamecg",
  western: "catWestern",
  "non-h": "catNonH",
  nonh: "catNonH",
  image_set: "catImageSet",
  imageset: "catImageSet",
  cosplay: "catCosplay",
  asianporn: "catAsianporn",
  misc: "catMisc",
  other: "catMisc",
  private: "catMisc",
  deleted: "catDeleted",
};

export function categoryToken(category: string | null | undefined): string {
  return CATEGORY_TOKENS[category ?? ""] ?? "--gv-cat-misc";
}

export function categoryLabelKey(category: string | null | undefined): string {
  return CATEGORY_LABELS[category ?? ""] ?? "catMisc";
}

export function categoryBadge(
  category: string | null | undefined,
  t: Translate,
): GalleryBadge {
  const label = t(`legacy.${categoryLabelKey(category)}`);
  return {
    label,
    tone: "category",
    colorToken: categoryToken(category),
    title: label,
  };
}

export function favoriteToGalleryItem(
  item: FavoriteItem,
  orderBy?: string,
): GalleryItem {
  const tags = Array.isArray(item.tags) ? item.tags : [];
  const displayedDate =
    orderBy === "posted_at_desc"
      ? (item.posted_at ?? null)
      : (item.first_seen_at ?? null);
  return {
    id: item.gid,
    gid: item.gid,
    token: item.token || null,
    title: item.title?.trim() || `gid ${item.gid}`,
    category: item.category ?? "misc",
    page_count: item.page_count ?? 0,
    cover_url: item.cover_url ?? null,
    tags,
    tag_count: tags.length,
    uploader: item.note?.trim() || null,
    posted_at: displayedDate,
    file_size: item.file_size ?? null,
    favorite: true,
    favorite_category: item.favcat,
    in_library: item.is_local,
    local_note: item.note,
  };
}

export function favoriteBadges(item: GalleryItem, t: Translate): GalleryBadge[] {
  const source = item.in_library
    ? t("favorites.list.local")
    : t("favorites.list.cloud");
  return [
    {
      label: source,
      tone: item.in_library ? "primary" : "tertiary",
      title: source,
    },
    categoryBadge(item.category, t),
  ];
}

export function favoriteFolderTitle(
  name: string | null | undefined,
  favcat: number,
  t: Translate,
): string {
  const trimmed = (name ?? "").trim();
  return trimmed || t("favorites.list.fallbackName", { n: favcat });
}

export const FAV_TABLE_COLUMNS: readonly TableColumn[] = [
  { key: "selection", labelKey: "select", width: 40, align: "center", priority: 65 },
  { key: "cover", labelKey: "cover", width: 56, align: "center", priority: 100, pinned: true },
  {
    key: "title",
    labelKey: "title",
    minWidth: 160,
    flex: 1,
    align: "start",
    priority: 100,
    pinned: true,
    sortKey: "title",
    defaultDirection: "asc",
  },
  { key: "category", labelKey: "category", width: 96, align: "start", hideBelow: 520, priority: 20 },
  { key: "tags", labelKey: "tags", minWidth: 240, flex: 0.8, align: "start", hideBelow: 640, priority: 15 },
  { key: "pages", labelKey: "pages", width: 64, align: "end", priority: 70 },
  { key: "size", labelKey: "size", width: 80, align: "end", hideBelow: 720, priority: 30 },
  { key: "status", labelKey: "status", width: 72, align: "center", hideBelow: 720, priority: 50 },
];

export function favTableSort(orderBy: string): SortState | null {
  if (orderBy === "title_asc") return { key: "title", direction: "asc" };
  if (orderBy === "title_desc") return { key: "title", direction: "desc" };
  return null;
}

