<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { RouterLink, useRoute } from "vue-router";
import Icon from "@/components/icons/Icon.vue";
import { isNavActive, type NavDestination } from "./navigation";

const props = withDefaults(
  defineProps<{
    item: NavDestination;
    variant?: "drawer" | "rail" | "bottom";
  }>(),
  { variant: "drawer" },
);

const { t } = useI18n();
const route = useRoute();

const targetTo = computed(() => {
  // Touch route.path so lastMaintenancePath re-evaluates after navigation.
  void route.path;
  return props.item.resolveTo ? props.item.resolveTo() : props.item.to;
});

const active = computed(() => isNavActive(props.item, route));
</script>

<template>
  <RouterLink
    :to="targetTo"
    class="nav-link"
    :class="[
      `nav-link--${variant}`,
      { 'nav-link--active': active, 'router-link-active': active },
    ]"
    :aria-current="active ? 'page' : undefined"
    :data-nav="item.labelKey"
  >
    <span class="nav-link__indicator">
      <Icon :name="item.icon" size="lg" />
    </span>
    <span class="nav-link__label">{{ t(item.labelKey) }}</span>
  </RouterLink>
</template>

<style scoped>
.nav-link {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--gv-space-3);
  min-height: 40px;
  margin: 0 var(--gv-space-2);
  padding: 0 var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-large);
  text-decoration: none;
  transition:
    background-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    color var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.nav-link:hover {
  background: color-mix(in srgb, var(--gv-color-on-surface) 8%, transparent);
  color: var(--gv-color-on-surface);
}

.nav-link--drawer.nav-link--active {
  background: color-mix(in srgb, var(--gv-color-primary) 12%, transparent);
  color: var(--gv-color-primary-text);
}

/* DESIGN.md §2.8 / C01: 3px left amber indicator bar on active drawer item. */
.nav-link--drawer.nav-link--active::before {
  content: "";
  position: absolute;
  top: var(--gv-space-2);
  bottom: var(--gv-space-2);
  left: 0;
  width: 3px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
}

.nav-link__indicator {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--gv-size-icon-lg);
  height: var(--gv-size-icon-lg);
}

.nav-link__label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Rail: icon over a small label; the whole pill is the selection container. */
.nav-link--rail {
  flex-direction: column;
  gap: 2px;
  min-height: 48px;
  margin: 0 var(--gv-space-1);
  padding: 4px 0;
  border-radius: var(--gv-radius-md);
}

.nav-link--rail.nav-link--active {
  background: var(--gv-color-secondary-container);
  color: var(--gv-color-primary-text);
}

.nav-link--rail .nav-link__label {
  max-width: 100%;
  font: var(--gv-type-label-small);
  text-align: center;
}

/* Bottom bar: 5 fixed slots with >=44px touch height; indicator pill carries selection. */
.nav-link--bottom {
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 2px;
  min-height: var(--gv-size-touch);
  margin: 0;
  padding: var(--gv-space-1) 0;
  border-radius: var(--gv-radius-md);
  font: var(--gv-type-label-small);
}

.nav-link--bottom.nav-link--active {
  background: transparent;
  color: var(--gv-color-primary-text);
}

.nav-link--bottom .nav-link__indicator {
  width: 40px;
  height: 24px;
  border-radius: var(--gv-radius-full);
  transition: background-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.nav-link--bottom.nav-link--active .nav-link__indicator {
  background: color-mix(in srgb, var(--gv-color-primary) 16%, transparent);
  color: var(--gv-color-primary-text);
}

.nav-link--bottom .nav-link__label {
  font: var(--gv-type-label-small);
}
</style>
