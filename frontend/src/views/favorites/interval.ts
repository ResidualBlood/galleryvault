export type IntervalUnit = "minutes" | "hours" | "days";

export const MIN_POLL_INTERVAL_MINUTES = 10;

export interface IntervalParts {
  value: number;
  unit: IntervalUnit;
}

/**
 * Pick the cleanest exact unit (days / hours / minutes) without losing
 * precision: 4320 -> 3 days, 720 -> 12 hours, 90 -> 90 minutes, 10 -> 10 minutes.
 */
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

/**
 * Whether `totalMinutes` can be represented losslessly as an integer in `unit`.
 * Minutes can always represent any valid interval; hours require a multiple of
 * 60; days require a multiple of 1440.
 */
export function canRepresentInUnit(totalMinutes: number, unit: IntervalUnit): boolean {
  const safe = Math.max(MIN_POLL_INTERVAL_MINUTES, Math.trunc(Number(totalMinutes) || 720));
  if (unit === "minutes") return true;
  if (unit === "hours") return safe >= 60 && safe % 60 === 0;
  return safe >= 1440 && safe % 1440 === 0;
}

/** Convert (value, unit) back to integer minutes clamped to the >=10 min floor. */
export function intervalToMinutes(value: number, unit: IntervalUnit): number {
  const numeric = Math.max(1, Math.trunc(Number(value) || 1));
  const multiplier = unit === "days" ? 1440 : unit === "hours" ? 60 : 1;
  return Math.max(MIN_POLL_INTERVAL_MINUTES, numeric * multiplier);
}

/**
 * Losslessly convert `totalMinutes` into `nextUnit`. Returns `null` when
 * `totalMinutes` is not an exact integer multiple of `nextUnit` so callers
 * never silently round or mutate the stored interval.
 */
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
