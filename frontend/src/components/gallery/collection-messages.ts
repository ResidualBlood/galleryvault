import { i18n } from "@/i18n";
import zhCollection from "@/locales/zh/collection.json";
import enCollection from "@/locales/en/collection.json";

let registered = false;

export function ensureCollectionMessages(): void {
  if (registered) return;
  registered = true;
  i18n.global.mergeLocaleMessage("zh", { collection: zhCollection });
  i18n.global.mergeLocaleMessage("en", { collection: enCollection });
}
