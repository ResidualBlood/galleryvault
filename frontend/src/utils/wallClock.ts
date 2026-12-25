const WALL_CLOCK_DATE_RE =
  /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$/;

export interface WallClockDateParts {
  year: number;
  month: number;
  day: number;
  dateText: string;
  normalized: string;
}

export function isWallClockDateText(value: string): boolean {
  return WALL_CLOCK_DATE_RE.test(value);
}

export function parseWallClockDate(
  value: string,
  options?: { minYear?: number },
): WallClockDateParts | null {
  const match = WALL_CLOCK_DATE_RE.exec(value);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (options?.minYear !== undefined && year < options.minYear) return null;
  const check = new Date(Date.UTC(year, month - 1, day));
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    return null;
  }
  const dateText = `${match[1]}-${match[2]}-${match[3]}`;
  if (match[4] !== undefined && match[5] !== undefined) {
    const hour = Number(match[4]);
    const minute = Number(match[5]);
    const second = match[6] !== undefined ? Number(match[6]) : 0;
    if (hour > 23 || minute > 59 || second > 59) return null;
    return {
      year,
      month,
      day,
      dateText,
      normalized: `${dateText} ${match[4]}:${match[5]}`,
    };
  }
  return {
    year,
    month,
    day,
    dateText,
    normalized: dateText,
  };
}
