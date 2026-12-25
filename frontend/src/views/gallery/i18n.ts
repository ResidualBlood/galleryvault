import { i18n } from "@/i18n";
import enGallery from "@/locales/en/gallery.json";
import zhGallery from "@/locales/zh/gallery.json";

i18n.global.mergeLocaleMessage("zh", { gallery: zhGallery });
i18n.global.mergeLocaleMessage("en", { gallery: enGallery });

export {};
