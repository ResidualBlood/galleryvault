import { beforeEach, describe, expect, it } from "vitest";
import {
  bottomDestinations,
  isNavActive,
  lastMaintenancePath,
  MAINTENANCE_LAST_PATH_KEY,
  navDestinations,
  rememberMaintenancePath,
} from "../navigation";

describe("shell navigation consolidation", () => {
  beforeEach(() => {
    localStorage.removeItem(MAINTENANCE_LAST_PATH_KEY);
  });

  it("exposes 12 consolidated destinations and 4 fixed bottom bar slots (+ More = 5)", () => {
    expect(navDestinations).toHaveLength(12);
    expect(bottomDestinations.map((d) => d.labelKey)).toEqual([
      "app.nav.browse",
      "app.nav.online",
      "app.nav.library",
      "app.nav.downloads",
    ]);
  });

  it("highlights Maintenance Center across all maintenance sub-routes and Favorites on /favorites/manage", () => {
    const maintenance = navDestinations.find((d) => d.labelKey === "app.nav.maintenance")!;
    const favorites = navDestinations.find((d) => d.labelKey === "app.nav.favorites")!;

    for (const target of [
      { name: "duplicates", path: "/duplicates" },
      { name: "duplicates-cross-gid", path: "/duplicates/cross-gid" },
      { name: "favorites-manage", path: "/duplicates/favorites" },
      { name: "recycle", path: "/recycle" },
      { name: "integrity", path: "/integrity" },
      { name: "archive", path: "/archive" },
    ]) {
      expect(isNavActive(maintenance, target), `maintenance active on ${target.path}`).toBe(true);
      expect(isNavActive(favorites, target), `favorites inactive on ${target.path}`).toBe(false);
    }

    for (const target of [
      { name: "favorites", path: "/favorites" },
      { name: "favorites-list", path: "/favorites/1" },
      { name: "favorites-manage", path: "/favorites/manage" },
      { name: "favorites-ignored", path: "/favorites/ignored" },
    ]) {
      expect(isNavActive(favorites, target), `favorites active on ${target.path}`).toBe(true);
      expect(isNavActive(maintenance, target), `maintenance inactive on ${target.path}`).toBe(
        false,
      );
    }
  });

  it("remembers the last visited maintenance sub-page and defaults to /duplicates", () => {
    expect(lastMaintenancePath()).toBe("/duplicates");
    rememberMaintenancePath("/browse");
    expect(lastMaintenancePath()).toBe("/duplicates");

    rememberMaintenancePath("/integrity?page=2");
    expect(lastMaintenancePath()).toBe("/integrity");

    rememberMaintenancePath("/recycle");
    expect(lastMaintenancePath()).toBe("/recycle");
  });
});
