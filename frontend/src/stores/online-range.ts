export function isDateText(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

export function todayUtc(): string {
  return new Date().toISOString().slice(0, 10);
}

export function postedDay(item: {
  posted_text?: string | null;
  posted?: string | number | null;
}): string {
  const text = item.posted_text?.trim().slice(0, 10);
  if (isDateText(text)) return text;
  if (typeof item.posted === "number" && item.posted > 0) {
    return new Date(item.posted * 1000).toISOString().slice(0, 10);
  }
  return "";
}

export function dateInRange(day: string, from: string, to: string): boolean {
  if (!day) return false;
  return (!from || day >= from) && (!to || day <= to);
}

export function normalizePageBound(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

export function isPageBound(value: number | null): boolean {
  return value === null || (Number.isInteger(value) && value > 0);
}

export type PageRangeProblem = "pagesInvalid" | "minPagesLimit" | "maxPagesLimit" | "pagesNarrow";

export function pageRangeProblem(
  min: number | null,
  max: number | null,
): PageRangeProblem | null {
  if (!isPageBound(min) || !isPageBound(max)) return "pagesInvalid";
  if (min !== null && min > 1000) return "minPagesLimit";
  if (max !== null && max < 10) return "maxPagesLimit";
  if (min !== null && max !== null && (max - min < 20 || min * 5 > max * 4)) return "pagesNarrow";
  return null;
}
