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

/** Convert (value, unit) back to integer minutes clamped to the >=10 min floor. */
export function intervalToMinutes(value: number, unit: IntervalUnit): number {
  const numeric = Math.max(1, Math.trunc(Number(value) || 1));
  const multiplier = unit === "days" ? 1440 : unit === "hours" ? 60 : 1;
  return Math.max(MIN_POLL_INTERVAL_MINUTES, numeric * multiplier);
}

/** Convert an existing minute value when the user switches the unit selector. */
export function convertMinutesToUnit(totalMinutes: number, nextUnit: IntervalUnit): number {
  const safe = Math.max(MIN_POLL_INTERVAL_MINUTES, Math.trunc(Number(totalMinutes) || 720));
  if (nextUnit === "days") return Math.max(1, Math.round(safe / 1440));
  if (nextUnit === "hours") return Math.max(1, Math.round(safe / 60));
  return Math.max(MIN_POLL_INTERVAL_MINUTES, safe);
}
