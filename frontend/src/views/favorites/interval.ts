export type IntervalUnit = "minutes" | "hours" | "days";

export const MIN_POLL_INTERVAL_MINUTES = 10;

export interface IntervalParts {
  value: number;
  unit: IntervalUnit;
}

export function splitIntervalMinutes(totalMinutes: number): IntervalParts {
  const safe = Math.max(MIN_POLL_INTERVAL_MINUTES, Math.trunc(Number(totalMinutes) || 720));
  if (safe >= 1440 && safe % 1440 === 0) {
    return { value: safe / 1440, unit: "days" };
  }
  if (safe >= 60 && safe % 60 === 0) {
    return { value: safe / 60, unit: "hours" };
  }
  return { value: safe, unit: "minutes" };
}

export function canRepresentInUnit(totalMinutes: number, unit: IntervalUnit): boolean {
  const safe = Math.max(MIN_POLL_INTERVAL_MINUTES, Math.trunc(Number(totalMinutes) || 720));
  if (unit === "minutes") return true;
  if (unit === "hours") return safe >= 60 && safe % 60 === 0;
  return safe >= 1440 && safe % 1440 === 0;
}

export function intervalToMinutes(value: number, unit: IntervalUnit): number {
  const numeric = Math.max(1, Math.trunc(Number(value) || 1));
  const multiplier = unit === "days" ? 1440 : unit === "hours" ? 60 : 1;
  return Math.max(MIN_POLL_INTERVAL_MINUTES, numeric * multiplier);
}

export function convertMinutesToUnit(
  totalMinutes: number,
  nextUnit: IntervalUnit,
): number | null {
  const safe = Math.max(MIN_POLL_INTERVAL_MINUTES, Math.trunc(Number(totalMinutes) || 720));
  if (!canRepresentInUnit(safe, nextUnit)) return null;
  if (nextUnit === "days") return safe / 1440;
  if (nextUnit === "hours") return safe / 60;
  return safe;
}
