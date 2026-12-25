import {
  computed,
  inject,
  isRef,
  provide,
  type ComputedRef,
  type InjectionKey,
  type Ref,
} from "vue";

export type ControlSize = "xl" | "lg" | "md" | "sm";

export type LegacyControlSize = "default" | "compact" | "small";
export type ControlSizeProp = ControlSize | LegacyControlSize;

export const gvControlSize: InjectionKey<ComputedRef<ControlSize>> = Symbol("gvControlSize");

export function provideControlSize(size: ControlSize | Ref<ControlSize>): ComputedRef<ControlSize> {
  const resolved = computed(() => (isRef(size) ? size.value : size));
  provide(gvControlSize, resolved);
  return resolved;
}

export function resolveControlSize(
  explicit?: ControlSizeProp,
  inherited?: ControlSize,
): ControlSize {
  if (explicit === "compact" || explicit === "small") return "sm";
  if (explicit && explicit !== "default") return explicit;
  return inherited ?? "lg";
}

export function useControlSize(explicit?: ControlSizeProp): ComputedRef<ControlSize> {
  const inherited = inject(gvControlSize, null);
  return computed(() => resolveControlSize(explicit, inherited?.value));
}

export function controlIconSize(size: ControlSize): "dense" | "md" {
  return size === "sm" ? "dense" : "md";
}
