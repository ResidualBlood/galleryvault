<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Tabs, { type TabItem } from "@/components/ui/Tabs.vue";
import { ensureMaintenanceMessages } from "../i18n";

ensureMaintenanceMessages();

const props = withDefaults(defineProps<{ active?: string }>(), {
  active: "",
});

const { t } = useI18n();
const route = useRoute();
const router = useRouter();

const ROUTE_TO_TAB: Record<string, string> = {
  recycle: "recycle",
  duplicates: "duplicates",
  "favorites-manage": "favmanage",
  "duplicates-cross-gid": "dupxgid",
  integrity: "integrity",
  archive: "archive",
};

const ALIAS_TO_TAB: Record<string, string> = {
  favorites: "favmanage",
  crossGid: "dupxgid",
};

const activeTab = computed(() => {
  if (props.active) return ALIAS_TO_TAB[props.active] ?? props.active;
  return ROUTE_TO_TAB[String(route.name ?? "")] ?? "";
});

/** Destinations are resolved once so the shared Tabs component can render links. */
const tabs = computed<TabItem[]>(() =>
  [
    { key: "recycle", name: "recycle", fallback: "/recycle", label: t("maintenance.shared.tabs.recycle") },
    { key: "duplicates", name: "duplicates", fallback: "/duplicates", label: t("maintenance.shared.tabs.duplicates") },
    {
      key: "favmanage",
      name: "favorites-manage",
      fixedPath: "/duplicates/favorites",
      fallback: "/duplicates/favorites",
      label: t("maintenance.shared.tabs.favorites"),
    },
    {
      key: "dupxgid",
      name: "duplicates-cross-gid",
      fallback: "/duplicates/cross-gid",
      label: t("maintenance.shared.tabs.crossGid"),
    },
    { key: "integrity", name: "integrity", fallback: "/integrity", label: t("maintenance.shared.tabs.integrity") },
    { key: "archive", name: "archive", fallback: "/archive", label: t("maintenance.shared.tabs.archive") },
  ].map((tab) => ({
    value: tab.key,
    label: tab.label,
    to:
      "fixedPath" in tab && tab.fixedPath
        ? tab.fixedPath
        : router.hasRoute(tab.name)
          ? router.resolve({ name: tab.name }).fullPath
          : tab.fallback,
  })),
);
</script>

<template>
  <Tabs
    :items="tabs"
    :active="activeTab"
    :label="t('maintenance.shared.tabs.label')"
    testid="maintenance-tabs"
  />
</template>
