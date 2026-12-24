<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import OnlineReaderShell from "./OnlineReaderShell.vue";

const route = useRoute();
const router = useRouter();

function param(name: string): string {
  const raw = route.params[name];
  return String(Array.isArray(raw) ? raw[0] : (raw ?? ""));
}

const gid = computed(() => {
  const value = Number.parseInt(param("gid"), 10);
  return Number.isFinite(value) && value > 0 ? value : 0;
});

const token = computed(() => param("token"));

const exactPage = computed(() => {
  const raw = route.query.exact;
  const value = Array.isArray(raw) ? raw[0] : raw;
  return value === "1" || value === "true";
});

const initialPage = computed<number | null>(() => {
  const value = Number.parseInt(param("page"), 10);
  if (!Number.isFinite(value) || value < 0) return null;
  if (value === 0) return exactPage.value ? 0 : null;
  return value;
});

function openDetail(): void {
  if (!gid.value || !token.value) {
    void router.push({ name: "online" });
    return;
  }
  void router.push({
    name: "online-detail",
    params: { gid: gid.value, token: token.value },
  });
}

function onPageChange(page: number): void {
  if (!gid.value || !token.value) return;
  const nextPage = Number.isFinite(page) ? Math.max(0, Math.trunc(page)) : 0;
  const query = { ...route.query };
  if (nextPage > 0) delete query.exact;
  void router.replace({
    name: "online-reader",
    params: { gid: gid.value, token: token.value, page: nextPage },
    query,
  });
}

</script>

<template>
  <OnlineReaderShell
    v-if="gid && token"
    :gid="gid"
    :token="token"
    :initial-page="initialPage"
    @close="openDetail"
    @page-change="onPageChange"
  />
  <p v-else class="online-reader-invalid" data-testid="online-reader-invalid">
    {{ $t("onlineReader.loadFailed") }}
  </p>
</template>

<style scoped>
.online-reader-invalid {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  margin: 0;
  padding: var(--gv-space-5);
  background: var(--gv-color-reader-surface);
  color: var(--gv-color-reader-on-surface);
  font: var(--gv-type-body-large);
  text-align: center;
}
</style>
