import { ref, type Ref } from "vue";

export const MODAL_ATTR = "data-gv-modal";

export function findModalHost(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  const open = document.querySelectorAll<HTMLElement>(`[${MODAL_ATTR}]`);
  return open.length ? (open[open.length - 1] ?? null) : null;
}

export interface ModalHost {
  host: Ref<string | HTMLElement>;
  refresh: () => void;
  reset: () => void;
}

export function useModalHost(): ModalHost {
  const host = ref<string | HTMLElement>(findModalHost() ?? "body");

  function refresh(): void {
    host.value = findModalHost() ?? "body";
  }

  function reset(): void {
    host.value = "body";
  }

  return { host, refresh, reset };
}
