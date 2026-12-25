import { i18n } from "@/i18n";
import zhMaintenance from "@/locales/zh/maintenance.json";
import enMaintenance from "@/locales/en/maintenance.json";

let registered = false;

export function ensureMaintenanceMessages(): void {
  if (registered) return;
  registered = true;
  i18n.global.mergeLocaleMessage("zh", { maintenance: zhMaintenance });
  i18n.global.mergeLocaleMessage("en", { maintenance: enMaintenance });
}
