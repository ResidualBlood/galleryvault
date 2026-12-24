import { i18n } from "@/i18n";
import zhLibrary from "@/locales/zh/library.json";
import enLibrary from "@/locales/en/library.json";

let registered = false;

export function ensureLibraryMessages(): void {
  if (registered) return;
  registered = true;
  i18n.global.mergeLocaleMessage("zh", { library: zhLibrary });
  i18n.global.mergeLocaleMessage("en", { library: enLibrary });
}
