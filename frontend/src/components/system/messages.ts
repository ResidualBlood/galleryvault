import { i18n } from "@/i18n";
import zhSystem from "@/locales/zh/system.json";
import enSystem from "@/locales/en/system.json";

let registered = false;

export function ensureSystemMessages(): void {
  if (registered) return;
  registered = true;
  i18n.global.mergeLocaleMessage("zh", { system: zhSystem });
  i18n.global.mergeLocaleMessage("en", { system: enSystem });
}

ensureSystemMessages();
