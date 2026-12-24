export interface LocalizedUpdateError {
  tone: "info" | "error";
  summary: string;
  guidance: string;
  raw: string;
}

type Translator = (key: string, params?: Record<string, unknown>) => string;

/**
 * Map raw backend English error/status strings from gallery update detection
 * and finalization into user-facing localized summaries and next-step guidance.
 */
export function formatUpdateError(rawMessage: string, t: Translator): LocalizedUpdateError {
  const raw = rawMessage.trim();
  if (/^waiting\s+for\s+ingest\b/i.test(raw)) {
    return {
      tone: "info",
      summary: t("maintenance.updates.errors.waitingIngestSummary"),
      guidance: t("maintenance.updates.errors.waitingIngestGuidance"),
      raw,
    };
  }
  const ambiguous = /^ambiguous:\s*(\d+)\s+local\s+galler(?:y|ies)\s+match/i.exec(raw);
  if (ambiguous) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.ambiguousSummary", {
        n: Number(ambiguous[1]) || 2,
      }),
      guidance: t("maintenance.updates.errors.ambiguousGuidance"),
      raw,
    };
  }
  if (/^unconfirmed:/i.test(raw)) {
    return {
      tone: "info",
      summary: t("maintenance.updates.errors.unconfirmedSummary"),
      guidance: t("maintenance.updates.errors.unconfirmedGuidance"),
      raw,
    };
  }
  if (/^stale:/i.test(raw)) {
    return {
      tone: "info",
      summary: t("maintenance.updates.errors.staleSummary"),
      guidance: t("maintenance.updates.errors.staleGuidance"),
      raw,
    };
  }
  if (/ehparseerror|parse\s+error|failed\s+to\s+parse/i.test(raw)) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.parseSummary"),
      guidance: t("maintenance.updates.errors.parseGuidance"),
      raw,
    };
  }
  if (/finalize\s+error/i.test(raw)) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.finalizeSummary"),
      guidance: t("maintenance.updates.errors.finalizeGuidance"),
      raw,
    };
  }
  if (
    /rate\s*limit|too\s+many\s+requests|ip\s*ban|temporarily\s+restricted|(?:http|status(?:_code)?|code|error|\()\s*[:=]?\s*(?:429|509)\b|\b(?:429|509)\s+(?:too\s+many|rate|bandwidth|limit)/i.test(
      raw,
    )
  ) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.rateLimitSummary"),
      guidance: t("maintenance.updates.errors.rateLimitGuidance"),
      raw,
    };
  }
  if (/timeout|timed\s*out|connecterror|connection|network/i.test(raw)) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.networkSummary"),
      guidance: t("maintenance.updates.errors.networkGuidance"),
      raw,
    };
  }
  if (
    /expunged|gallerygone|not\s+found|deleted|(?:http|status(?:_code)?|code|error|\()\s*[:=]?\s*404\b|\b404\s+not\s+found\b/i.test(
      raw,
    )
  ) {
    return {
      tone: "error",
      summary: t("maintenance.updates.errors.goneSummary"),
      guidance: t("maintenance.updates.errors.goneGuidance"),
      raw,
    };
  }
  return {
    tone: "error",
    summary: t("maintenance.updates.errors.genericSummary"),
    guidance: t("maintenance.updates.errors.genericGuidance"),
    raw,
  };
}
