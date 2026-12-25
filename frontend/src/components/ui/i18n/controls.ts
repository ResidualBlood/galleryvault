import { i18n } from "@/i18n";
import zhUi from "@/locales/zh/ui.json";
import enUi from "@/locales/en/ui.json";

let registered = false;

export function ensureControlMessages(): void {
  if (registered) return;
  registered = true;
  i18n.global.mergeLocaleMessage("zh", { ui: zhUi });
  i18n.global.mergeLocaleMessage("en", { ui: enUi });
}
