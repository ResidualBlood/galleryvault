import { ApiError } from "./client";

/**
 * Structured error payload defined in docs/specs/dedup-series.md §8.1:
 * `{"detail": {"code": "<value>", "message": "<human text>", ...}}`.
 */
export interface StructuredApiError {
  code: string;
  message?: string;
  [key: string]: unknown;
}

export function apiErrorDetail(cause: unknown): StructuredApiError | null {
  if (!(cause instanceof ApiError)) return null;
  const detail = cause.detail;
  if (!detail || typeof detail !== "object" || !("code" in detail)) return null;
  const code = (detail as { code?: unknown }).code;
  if (typeof code !== "string" || !code) return null;
  return detail as StructuredApiError;
}

export function apiErrorCode(cause: unknown): string {
  return apiErrorDetail(cause)?.code ?? "";
}

export function isDeleteBusyError(cause: unknown): boolean {
  return cause instanceof ApiError && cause.status === 409 && apiErrorCode(cause) === "delete_busy";
}

export function isDeleteUncertainError(cause: unknown): boolean {
  return cause instanceof ApiError && (cause.code === "timeout" || cause.code === "network");
}

export function formatDeleteError(
  cause: unknown,
  t: (key: string) => string,
  fallback = "",
): string {
  if (isDeleteBusyError(cause)) return t("common.deleteBusy");
  if (cause instanceof Error && cause.message) return cause.message;
  return fallback || String(cause);
}
