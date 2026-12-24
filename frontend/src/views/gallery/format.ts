const CATEGORY_ALIASES: Record<string, string> = {
  "non-h": "nonh",
  nonh: "nonh",
  "image-set": "imageset",
  image_set: "imageset",
  imageset: "imageset",
  "artist-cg": "artistcg",
  artist_cg: "artistcg",
  artistcg: "artistcg",
  "game-cg": "gamecg",
  game_cg: "gamecg",
  gamecg: "gamecg",
  "asian-porn": "asianporn",
  asian_porn: "asianporn",
  asianporn: "asianporn",
  doujinshi: "doujinshi",
  manga: "manga",
  western: "western",
  cosplay: "cosplay",
  misc: "misc",
  private: "private",
  other: "other",
};

export const KNOWN_CATEGORY_KEYS = new Set(Object.values(CATEGORY_ALIASES));

export function parseGalleryId(raw: unknown): number | null {
  if (typeof raw !== "string" && typeof raw !== "number") return null;
  const value = String(raw).trim();
  if (!/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

export function categoryKey(category?: string | null): string {
  const raw = String(category ?? "")
    .trim()
    .toLowerCase();
  if (!raw) return "misc";
  const mapped = CATEGORY_ALIASES[raw] ?? raw.replace(/\s+/g, "");
  return KNOWN_CATEGORY_KEYS.has(mapped) ? mapped : "misc";
}

export function formatBytes(bytes?: number | null): string {
  if (bytes === null || bytes === undefined) return "";
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  const digits = unit === 0 ? 0 : size >= 10 ? 0 : 1;
  return `${size.toFixed(digits)} ${units[unit]}`;
}

export function formatDate(iso?: string | null, locale = "zh-CN"): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(date);
  } catch {
    return date.toISOString().slice(0, 10);
  }
}

export function formatRating(rating?: number | null): string {
  if (rating === null || rating === undefined) return "";
  const value = Number(rating);
  if (!Number.isFinite(value)) return "";
  return value.toFixed(2);
}

const WALL_CLOCK_DATE_RE =
  /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$/;

export function formatPosted(
  value?: string | number | null,
  locale = "zh-CN",
): string {
  if (value === null || value === undefined || value === "") return "";
  const raw = String(value).trim();
  if (!raw) return "";

  const wall = WALL_CLOCK_DATE_RE.exec(raw);
  if (wall) {
    const year = Number(wall[1]);
    const month = Number(wall[2]);
    const day = Number(wall[3]);
    if (year <= 1970) return "";
    const date = new Date(Date.UTC(year, month - 1, day));
    if (
      date.getUTCFullYear() !== year ||
      date.getUTCMonth() !== month - 1 ||
      date.getUTCDate() !== day
    ) {
      return "";
    }
    if (wall[4] !== undefined && wall[5] !== undefined) {
      const hour = Number(wall[4]);
      const minute = Number(wall[5]);
      const second = wall[6] !== undefined ? Number(wall[6]) : 0;
      if (hour > 23 || minute > 59 || second > 59) return "";
    }
    try {
      return new Intl.DateTimeFormat(locale, {
        dateStyle: "medium",
        timeZone: "UTC",
      }).format(date);
    } catch {
      return `${wall[1]}-${wall[2]}-${wall[3]}`;
    }
  }

  let date: Date;
  if (/^\d+(?:\.\d+)?$/.test(raw)) {
    const numeric = Number(raw);
    if (!Number.isFinite(numeric) || numeric <= 0) return "";
    date = new Date(numeric < 1e11 ? numeric * 1000 : numeric);
  } else {
    date = new Date(raw);
  }
  if (Number.isNaN(date.getTime())) return "";
  if (date.getUTCFullYear() <= 1970) return "";

  try {
    return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(date);
  } catch {
    return date.toISOString().slice(0, 10);
  }
}
