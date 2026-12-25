import type { GalleryItem } from "@/api/library";
import type { ExpungedGallery, TrashGallery } from "@/api/recycle";
import { formatDate } from "@/stores/library";

export type RecycleItem = TrashGallery | ExpungedGallery;

export function isTrashItem(item: RecycleItem): item is TrashGallery {
  return "trashed_at" in item;
}

export function recycleDate(item: RecycleItem): string {
  const iso = isTrashItem(item) ? item.trashed_at : item.updated_at;
  return formatDate(iso);
}

export function recycleToGalleryItem(item: RecycleItem, statusLabel: string): GalleryItem {
  return {
    id: item.id,
    gid: item.gid ?? null,
    token: item.token ?? null,
    title: item.title || `#${item.id}`,
    category: isTrashItem(item) ? item.category || "other" : "other",
    page_count: item.page_count,
    cover_url: item.cover_url ?? null,
    tags: item.tags ?? [],
    tag_count: item.tag_count ?? item.tags?.length ?? 0,
    uploader: statusLabel,
    posted_at: isTrashItem(item) ? item.trashed_at ?? null : item.updated_at ?? null,
    reading_progress: isTrashItem(item) ? item.reading_progress ?? null : null,
  };
}
