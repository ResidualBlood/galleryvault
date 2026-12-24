import { fetchSettings, type AppSettings } from "@/api/settings";

let cached: AppSettings | null = null;
let pending: Promise<AppSettings | null> | null = null;

export function peekAppSettings(): AppSettings | null {
  return cached;
}

export function ensureAppSettings(force = false): Promise<AppSettings | null> {
  if (!force && cached) return Promise.resolve(cached);
  if (pending) return pending;
  pending = fetchSettings()
    .then((value) => {
      cached = value;
      return value;
    })
    .catch(() => cached)
    .finally(() => {
      pending = null;
    });
  return pending;
}

export function resetAppSettingsCache(): void {
  cached = null;
  pending = null;
}
