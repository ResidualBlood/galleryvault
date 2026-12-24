import type { FavoriteItem } from "@/api/favorites";
import type { AppSettings } from "@/api/settings";

export type CloudOpenMode = "app" | "external";

export type FavoriteOpenTarget =
  | { kind: "local"; id: number }
  | { kind: "online"; gid: number; token: string }
  | { kind: "external"; url: string };

export interface FavoriteOpenPlan {
  target: FavoriteOpenTarget;
  cookieFallback: boolean;
}

export function cloudOpenMode(settings: AppSettings | null | undefined): CloudOpenMode {
  return settings?.favorites_cloud_open === "external" ? "external" : "app";
}

export function onlineAccessAvailable(settings: AppSettings | null | undefined): boolean {
  return settings?.exhentai_cookie_configured !== false;
}

export function externalUrl(item: FavoriteItem): string {
  if (item.url && /^https?:\/\//i.test(item.url)) return item.url;
  return `https://e-hentai.org/g/${item.gid}/${encodeURIComponent(item.token)}/`;
}

export function planFavoriteOpen(
  item: FavoriteItem,
  settings: AppSettings | null | undefined,
): FavoriteOpenPlan {
  if (item.gallery_id) {
    return { target: { kind: "local", id: item.gallery_id }, cookieFallback: false };
  }
  const token = typeof item.token === "string" ? item.token.trim() : "";
  if (cloudOpenMode(settings) === "app" && token && onlineAccessAvailable(settings)) {
    return { target: { kind: "online", gid: item.gid, token }, cookieFallback: false };
  }
  return {
    target: { kind: "external", url: externalUrl(item) },
    cookieFallback: cloudOpenMode(settings) === "app" && Boolean(token) && !onlineAccessAvailable(settings),
  };
}
