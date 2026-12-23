import type { IconName } from "@/components/icons/registry";

/**
 * Single source of truth for the 12 navigation destinations.
 *
 * The drawer, rail, bottom bar and the mobile sheet all render from this table,
 * so a destination can never be reachable at one breakpoint and missing at
 * another (audit SH-02 / SH-04). Maintenance views (duplicates / recycle /
 * integrity / archive) are consolidated under one Maintenance Center entry
 * while preserving every existing route unchanged.
 */
export interface NavDestination {
  to: string;
  labelKey: string;
  icon: IconName;
  /** Route names that keep this destination highlighted. */
  matchRoutes?: readonly string[];
  /** Optional path prefix that wins over matchRoutes (e.g. `/duplicates/favorites`). */
  matchPathPrefix?: string;
  /** Path prefix that excludes this destination when another owns the alias. */
  excludePathPrefix?: string;
  /** Optional dynamic target resolver (e.g. last visited maintenance tab). */
  resolveTo?: () => string;
}

export interface NavGroup {
  id: "primary" | "explore" | "manage";
  /** Heading above the group in the drawer / sheet. */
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

/** Persist the most recently visited maintenance sub-page for one-click return. */
export function rememberMaintenancePath(path: string): void {
  const clean = path.split(/[?#]/)[0] || "";
  if (!MAINTENANCE_PATHS.has(clean)) return;
  try {
    localStorage.setItem(MAINTENANCE_LAST_PATH_KEY, clean);
  } catch {
    /* ignore storage errors in restricted contexts */
  }
}

/** Return the last visited maintenance sub-page, defaulting to `/duplicates`. */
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
        to: "/browse",
        labelKey: "app.nav.browse",
        icon: "browse",
        matchRoutes: ["browse"],
      },
      {
        to: "/online",
        labelKey: "app.nav.online",
        icon: "online",
        matchRoutes: ["online", "online-detail"],
      },
      {
        to: "/library",
        labelKey: "app.nav.library",
        icon: "library",
        matchRoutes: ["library", "gallery"],
      },
      {
        to: "/favorites",
        labelKey: "app.nav.favorites",
        icon: "favorites",
        matchRoutes: ["favorites", "favorites-list", "favorites-manage", "favorites-ignored"],
        excludePathPrefix: "/duplicates",
      },
      {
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
        to: "/series",
        labelKey: "app.nav.series",
        icon: "series",
        matchRoutes: ["series"],
      },
      {
        to: "/tags",
        labelKey: "app.nav.tags",
        icon: "tags",
        matchRoutes: ["tags"],
      },
      {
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
        to: "/updates",
        labelKey: "app.nav.updates",
        icon: "updates",
        matchRoutes: ["updates", "updates-ignored"],
      },
      {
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

/** Pinned at the bottom of the drawer / sheet, never scrolled out of reach. */
export const navFixed: NavDestination[] = [
  {
    to: "/settings",
    labelKey: "app.nav.settings",
    icon: "settings",
    matchRoutes: ["settings"],
  },
  {
    to: "/logs",
    labelKey: "app.nav.logs",
    icon: "logs",
    matchRoutes: ["logs"],
  },
];

/** All 12 destinations, in the order the navigation renders them. */
export const navDestinations: NavDestination[] = [
  ...navGroups.flatMap((group) => group.items),
  ...navFixed,
];

/** Grouped destinations without the pinned footer (drawer scroll area / rail). */
export const navScrollable: NavDestination[] = navGroups.flatMap((group) => group.items);

/**
 * Mobile bottom bar: 4 fixed destinations (Browse / Online / Library / Downloads)
 * plus the "More" button rendered by AppShell = 5 fixed touch slots.
 */
export const bottomDestinations: NavDestination[] = [
  navGroups[0].items[0], // browse
  navGroups[0].items[1], // online
  navGroups[0].items[2], // library
  navGroups[0].items[4], // downloads
];

export interface RouteMatchTarget {
  name?: string | symbol | null;
  path: string;
}

/** Determine whether a navigation destination matches the active route. */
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
