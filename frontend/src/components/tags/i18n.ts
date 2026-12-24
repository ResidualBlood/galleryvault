import { i18n } from "@/i18n";
import enTagsUi from "@/locales/en/tags-ui.json";
import zhTagsUi from "@/locales/zh/tags-ui.json";
import enGallery from "@/locales/en/gallery.json";
import zhGallery from "@/locales/zh/gallery.json";

i18n.global.mergeLocaleMessage("zh", {
  tagsUi: zhTagsUi,
  gallery: zhGallery,
});
i18n.global.mergeLocaleMessage("en", {
  tagsUi: enTagsUi,
  gallery: enGallery,
});
