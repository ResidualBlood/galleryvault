import type { IconName } from "@/components/icons/registry";

export interface NavDestination {
  id: string;
  to: string;
  labelKey: string;
  icon: IconName;
  matchRoutes?: readonly string[];
  matchPathPrefix?: string;
  excludePathPrefix?: string;
  resolveTo?: () => string;
}

export interface NavGroup {
  id: "primary" | "explore" | "manage";
  headingKey?: string;
  items: NavDestination[];
}

export const MAINTENANCE_LAST_PATH_KEY = "gv_maintenance_last_path";

const MAINTENANCE_PATHS = new Set([
  "/duplicates",
  "/duplicates/favorites",
  "/duplicates/cross-gid",
  "/recycle",
  "/integrity",
  "/archive",
]);

export function rememberMaintenancePath(path: string): void {
  const clean = path.split(/[?#]/)[0] || "";
  if (!MAINTENANCE_PATHS.has(clean)) return;
  try {
    localStorage.setItem(MAINTENANCE_LAST_PATH_KEY, clean);
  } catch {
    /* ignore storage errors in restricted contexts */
  }
}

export function lastMaintenancePath(): string {
  try {
    const saved = localStorage.getItem(MAINTENANCE_LAST_PATH_KEY);
    if (saved && MAINTENANCE_PATHS.has(saved)) return saved;
  } catch {
    /* ignore storage errors */
  }
  return "/duplicates";
}

export const navGroups: NavGroup[] = [
  {
    id: "primary",
    headingKey: "app.nav.primary",
    items: [
      {
        id: "browse",
        to: "/browse",
        labelKey: "app.nav.browse",
        icon: "browse",
        matchRoutes: ["browse"],
      },
      {
        id: "online",
        to: "/online",
        labelKey: "app.nav.online",
        icon: "online",
        matchRoutes: ["online", "online-detail"],
      },
      {
        id: "library",
        to: "/library",
        labelKey: "app.nav.library",
        icon: "library",
        matchRoutes: ["library", "gallery"],
      },
      {
        id: "favorites",
        to: "/favorites",
        labelKey: "app.nav.favorites",
        icon: "favorites",
        matchRoutes: ["favorites", "favorites-list", "favorites-manage", "favorites-ignored"],
        excludePathPrefix: "/duplicates",
      },
      {
        id: "downloads",
        to: "/downloads",
        labelKey: "app.nav.downloads",
        icon: "downloads",
        matchRoutes: ["downloads"],
      },
    ],
  },
  {
    id: "explore",
    headingKey: "app.nav.explore",
    items: [
      {
        id: "series",
        to: "/series",
        labelKey: "app.nav.series",
        icon: "series",
        matchRoutes: ["series"],
      },
      {
        id: "tags",
        to: "/tags",
        labelKey: "app.nav.tags",
        icon: "tags",
        matchRoutes: ["tags"],
      },
      {
        id: "history",
        to: "/history",
        labelKey: "app.nav.history",
        icon: "history",
        matchRoutes: ["history"],
      },
    ],
  },
  {
    id: "manage",
    headingKey: "app.nav.manage",
    items: [
      {
        id: "updates",
        to: "/updates",
        labelKey: "app.nav.updates",
        icon: "updates",
        matchRoutes: ["updates", "updates-ignored"],
      },
      {
        id: "maintenance",
        to: "/duplicates",
        labelKey: "app.nav.maintenance",
        icon: "maintenance",
        matchRoutes: [
          "duplicates",
          "duplicates-cross-gid",
          "recycle",
          "integrity",
          "archive",
        ],
        matchPathPrefix: "/duplicates",
        resolveTo: lastMaintenancePath,
      },
    ],
  },
];

export const navFixed: NavDestination[] = [
  {
    id: "settings",
    to: "/settings",
    labelKey: "app.nav.settings",
    icon: "settings",
    matchRoutes: ["settings"],
  },
  {
    id: "logs",
    to: "/logs",
    labelKey: "app.nav.logs",
    icon: "logs",
    matchRoutes: ["logs"],
  },
];

export const navDestinations: NavDestination[] = [
  ...navGroups.flatMap((group) => group.items),
  ...navFixed,
];

export const navScrollable: NavDestination[] = navGroups.flatMap((group) => group.items);

const BOTTOM_DESTINATION_IDS = ["browse", "online", "library", "downloads"] as const;

function requireDestination(id: string): NavDestination {
  const found = navDestinations.find((item) => item.id === id);
  if (!found) throw new Error(`Missing nav destination: ${id}`);
  return found;
}

export const bottomDestinations: NavDestination[] = BOTTOM_DESTINATION_IDS.map(
  requireDestination,
);

export interface RouteMatchTarget {
  name?: string | symbol | null;
  path: string;
}

export function isNavActive(item: NavDestination, route: RouteMatchTarget): boolean {
  const path = route.path || "";
  if (item.excludePathPrefix && path.startsWith(item.excludePathPrefix)) {
    return false;
  }
  if (item.matchPathPrefix && path.startsWith(item.matchPathPrefix)) {
    return true;
  }
  const routeName = typeof route.name === "string" ? route.name : "";
  if (item.matchRoutes && item.matchRoutes.length > 0) {
    return Boolean(routeName && item.matchRoutes.includes(routeName));
  }
  return path === item.to || path.startsWith(`${item.to}/`);
}
