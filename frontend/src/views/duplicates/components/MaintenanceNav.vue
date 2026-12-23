<script setup lang="ts">
/**
 * Thin passthrough over the unified MaintenanceTabs component.
 *
 * Kept as a wrapper to avoid merge conflicts with concurrent #798 work in
 * `views/duplicates/**`.
 */
import MaintenanceTabs from "@/views/updates/components/MaintenanceTabs.vue";
</script>

<template>
  <MaintenanceTabs />
</template>
