import { describe, expect, it } from "vitest";
import { i18n } from "@/i18n";
import { ensureMaintenanceMessages } from "../i18n";
import { formatUpdateError } from "../errorFormat";

ensureMaintenanceMessages();

describe("UpdatesView error localization", () => {
  it("translates ambiguous, EhParseError, finalize, and network messages in zh and en", () => {
    i18n.global.locale.value = "zh";
    const t = (key: string, params?: Record<string, unknown>) =>
      params ? i18n.global.t(key, params) : i18n.global.t(key);

    const amb = formatUpdateError("ambiguous: 2 local galleries match", t);
    expect(amb.summary).toContain("匹配到 2 本本地画廊");
    expect(amb.guidance).toContain("仍要更新此条");
    expect(amb.raw).toBe("ambiguous: 2 local galleries match");

    const parse = formatUpdateError("EhParseError: missing token", t);
    expect(parse.summary).toContain("解析失败");
    expect(parse.guidance).toContain("Cookie");

    const fin = formatUpdateError("Finalize error, will retry: EBUSY", t);
    expect(fin.summary).toContain("入库收尾失败");

    i18n.global.locale.value = "en";
    const ambEn = formatUpdateError("ambiguous: 3 local galleries match", t);
    expect(ambEn.summary).toContain("Matched 3 local galleries");
  });
});
