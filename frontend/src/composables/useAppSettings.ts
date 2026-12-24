import { fetchSettings, type AppSettings } from "@/api/settings";

let cached: AppSettings | null = null;
let pending: Promise<AppSettings | null> | null = null;
let generation = 0;

export function peekAppSettings(): AppSettings | null {
  return cached;
}

export function ensureAppSettings(force = false): Promise<AppSettings | null> {
  if (!force && cached) return Promise.resolve(cached);
  if (pending) return pending;
  const token = generation;
  const request = fetchSettings()
    .then((value) => {
      if (token === generation) cached = value;
      return value;
    })
    .catch(() => (token === generation ? cached : null))
    .finally(() => {
      if (pending === request) pending = null;
    });
  pending = request;
  return request;
}

export function resetAppSettingsCache(): void {
  generation += 1;
  cached = null;
  pending = null;
}
