import { describe, expect, it } from "vitest";
import { i18n } from "@/i18n";
import { ensureMaintenanceMessages } from "../i18n";
import { formatUpdateError } from "../errorFormat";

ensureMaintenanceMessages();

describe("UpdatesView error localization", () => {
  it("translates waiting-for-ingest as info and localizes real errors without GID false positives", () => {
    i18n.global.locale.value = "zh";
    const t = (key: string, params?: Record<string, unknown>) =>
      params ? i18n.global.t(key, params) : i18n.global.t(key);

    const waiting = formatUpdateError("waiting for ingest: gid 3404429 pending", t);
    expect(waiting.tone).toBe("info");
    expect(waiting.summary).toBe("等待新版入库，会自动继续");
    expect(waiting.guidance).toContain("无需手动重试");

    const amb = formatUpdateError("ambiguous: 2 local galleries match", t);
    expect(amb.tone).toBe("error");
    expect(amb.summary).toContain("匹配到 2 本本地画廊");
    expect(amb.guidance).toContain("仍要更新此条");
    expect(amb.raw).toBe("ambiguous: 2 local galleries match");

    const unconfirmed = formatUpdateError("unconfirmed: title match only, old copy kept", t);
    expect(unconfirmed.tone).toBe("info");
    expect(unconfirmed.summary).toBe("仅标题匹配，旧画廊已保留");
    expect(unconfirmed.guidance).toContain("更新选中");

    const stale = formatUpdateError("stale: local gallery changed, old copy kept", t);
    expect(stale.tone).toBe("info");
    expect(stale.summary).toBe("本地画廊已变化，旧画廊已保留");

    const parse = formatUpdateError("EhParseError: missing token", t);
    expect(parse.tone).toBe("error");
    expect(parse.summary).toContain("解析失败");
    expect(parse.guidance).toContain("Cookie");

    const fin = formatUpdateError("Finalize error, will retry: EBUSY", t);
    expect(fin.tone).toBe("error");
    expect(fin.summary).toContain("入库收尾失败");

    // GID containing 404/429/509 must NOT falsely match HTTP status codes.
    const gidDigits = formatUpdateError("unexpected error for gid 140429509", t);
    expect(gidDigits.tone).toBe("error");
    expect(gidDigits.summary).toBe("更新处理失败");

    // Genuine HTTP 404 / 429 / 509 errors still match.
    expect(formatUpdateError("HTTP 404 Not Found", t).summary).toContain("不可访问");
    expect(formatUpdateError("status=429 too many requests", t).summary).toContain("限流");
    expect(formatUpdateError("error 509 bandwidth limit", t).summary).toContain("限流");

    i18n.global.locale.value = "en";
    const waitingEn = formatUpdateError("waiting for ingest: task #9", t);
    expect(waitingEn.tone).toBe("info");
    expect(waitingEn.summary).toContain("Waiting for new version ingest");

    const ambEn = formatUpdateError("ambiguous: 3 local galleries match", t);
    expect(ambEn.summary).toContain("Matched 3 local galleries");
  });
});
