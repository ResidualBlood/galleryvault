export interface LocalizedUpdateError {
  summary: string;
  guidance: string;
  raw: string;
}

type Translator = (key: string, params?: Record<string, unknown>) => string;

/**
 * Map raw backend English error strings from gallery update detection/finalize
 * into user-facing localized summaries and next-step guidance.
 */
export function formatUpdateError(rawMessage: string, t: Translator): LocalizedUpdateError {
  const raw = rawMessage.trim();
  const ambiguous = /^ambiguous:\s*(\d+)\s+local\s+galler(?:y|ies)\s+match/i.exec(raw);
  if (ambiguous) {
    return {
      summary: t("maintenance.updates.errors.ambiguousSummary", {
        n: Number(ambiguous[1]) || 2,
      }),
      guidance: t("maintenance.updates.errors.ambiguousGuidance"),
      raw,
    };
  }
  if (/ehparseerror|parse\s+error|failed\s+to\s+parse/i.test(raw)) {
    return {
      summary: t("maintenance.updates.errors.parseSummary"),
      guidance: t("maintenance.updates.errors.parseGuidance"),
      raw,
    };
  }
  if (/finalize\s+error/i.test(raw)) {
    return {
      summary: t("maintenance.updates.errors.finalizeSummary"),
      guidance: t("maintenance.updates.errors.finalizeGuidance"),
      raw,
    };
  }
  if (/rate\s*limit|too\s+many\s+requests|429|509|ip\s*ban|temporarily\s+restricted/i.test(raw)) {
    return {
      summary: t("maintenance.updates.errors.rateLimitSummary"),
      guidance: t("maintenance.updates.errors.rateLimitGuidance"),
      raw,
    };
  }
  if (/timeout|timed\s*out|connecterror|connection|network/i.test(raw)) {
    return {
      summary: t("maintenance.updates.errors.networkSummary"),
      guidance: t("maintenance.updates.errors.networkGuidance"),
      raw,
    };
  }
  if (/404|expunged|gallerygone|not\s+found|deleted/i.test(raw)) {
    return {
      summary: t("maintenance.updates.errors.goneSummary"),
      guidance: t("maintenance.updates.errors.goneGuidance"),
      raw,
    };
  }
  return {
    summary: t("maintenance.updates.errors.genericSummary"),
    guidance: t("maintenance.updates.errors.genericGuidance"),
    raw,
  };
}
