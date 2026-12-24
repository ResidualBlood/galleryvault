export const MENU_ITEM_SELECTOR = '[role="menuitem"]:not(:disabled)';

const NAV_KEYS = new Set(["ArrowDown", "ArrowUp", "Home", "End"]);

export function menuItems(root: HTMLElement | null): HTMLElement[] {
  if (!root) return [];
  return [...root.querySelectorAll<HTMLElement>(MENU_ITEM_SELECTOR)];
}

export function focusFirstMenuItem(root: HTMLElement | null): void {
  menuItems(root)[0]?.focus();
}

export function isMenuNavKey(key: string): boolean {
  return NAV_KEYS.has(key);
}

export function focusMenuItemFor(root: HTMLElement | null, key: string): boolean {
  if (!NAV_KEYS.has(key)) return false;
  const items = menuItems(root);
  if (!items.length) return false;
  const current = items.indexOf(document.activeElement as HTMLElement);
  let next = 0;
  if (key === "End") next = items.length - 1;
  else if (key === "ArrowUp") next = current <= 0 ? items.length - 1 : current - 1;
  else if (key === "ArrowDown") next = current >= items.length - 1 ? 0 : current + 1;
  items[next]?.focus();
  return true;
}
