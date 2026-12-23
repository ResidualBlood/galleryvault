import { expect, test } from "./fixtures/mock";
import { expectNoHorizontalOverflow } from "./support/polish";

test.describe("@redesign Phase 1 & Phase 2 real-shell regression", () => {
  test("favorites at 1280px with 220px sidebar keeps name column >=120px and never wraps or overflows", async ({
    page,
  }) => {
    await page.route("**/api/favorites/categories", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          categories: [
            {
              favcat: 0,
              name: "精选画集收藏夹",
              cloud_count: 1372,
              local_count: 1360,
              cloud_size: 136 * 1024 * 1024 * 1024,
              local_size: 134 * 1024 * 1024 * 1024,
              enabled: true,
              mode: "incremental",
              poll_interval_minutes: 4320,
            },
            {
              favcat: 1,
              name: "长篇漫画合集",
              cloud_count: 4246,
              local_count: 4210,
              cloud_size: 418 * 1024 * 1024 * 1024,
              local_size: 412 * 1024 * 1024 * 1024,
              enabled: true,
              mode: "force",
              poll_interval_minutes: 90,
            },
          ],
        }),
      }),
    );
    await page.route("**/api/favorites/check-status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ running: false, categories: {} }),
      }),
    );

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/favorites");

    await expect(page.getByTestId("nav-drawer")).toBeVisible();
    await expect(page.getByTestId("favorites-kpis")).toBeVisible();
    await expect(page.getByTestId("favorites-table")).toBeVisible();
    await expectNoHorizontalOverflow(page);

    const metrics = await page.evaluate(() => {
      const drawer = document.querySelector<HTMLElement>('[data-testid="nav-drawer"]');
      const rows = [...document.querySelectorAll<HTMLElement>('[data-testid="favcat-row"]')];
      return {
        drawerWidth: drawer ? Math.round(drawer.getBoundingClientRect().width) : 0,
        rows: rows.map((row) => {
          const nameCell = row.querySelector<HTMLElement>(".favcats__cell--name");
          const nameText = row.querySelector<HTMLElement>(".favcats__name-text");
          const rect = nameCell?.getBoundingClientRect();
          const textRect = nameText?.getBoundingClientRect();
          return {
            cellWidth: rect ? Math.round(rect.width) : 0,
            textHeight: textRect ? Math.round(textRect.height) : 0,
          };
        }),
      };
    });

    expect(metrics.drawerWidth).toBe(220);
    expect(metrics.rows).toHaveLength(2);
    for (const row of metrics.rows) {
      expect(row.cellWidth, "name column must be >=120px at 1280px with sidebar").toBeGreaterThanOrEqual(
        120,
      );
      expect(row.textHeight, "folder name must stay single-line").toBeLessThanOrEqual(26);
    }
  });

  test("Maintenance Center highlights across maintenance routes and Favorites highlights on /favorites/manage", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/recycle");
    const drawer = page.getByTestId("nav-drawer");
    await expect(drawer.locator('[data-nav="app.nav.maintenance"]')).toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/#/integrity");
    await expect(drawer.locator('[data-nav="app.nav.maintenance"]')).toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/#/archive");
    await expect(drawer.locator('[data-nav="app.nav.maintenance"]')).toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/#/favorites/manage");
    await expect(drawer.locator('[data-nav="app.nav.favorites"]')).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  test("UpdatesView localizes ambiguous and EhParseError messages with guidance", async ({
    page,
  }) => {
    await page.route("**/api/updates/status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ detecting: false, counts: { failed: 2 } }),
      }),
    );
    await page.route("**/api/updates?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 2,
          items: [
            {
              id: 1,
              gallery_id: 10,
              old_gid: 1001,
              new_gid: 2001,
              title: "Ambiguous Gallery",
              favcat: 0,
              status: "failed",
              error_message: "ambiguous: 2 local galleries match",
            },
            {
              id: 2,
              gallery_id: 11,
              old_gid: 1002,
              new_gid: 2002,
              title: "Parse Error Gallery",
              favcat: 0,
              status: "failed",
              error_message: "EhParseError: missing token",
            },
          ],
        }),
      }),
    );

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/updates?state=failed");
    await expect(page.getByTestId("updates-table")).toBeVisible();

    const errors = page.getByTestId("updates-row-error");
    await expect(errors).toHaveCount(2);
    await expect(errors.nth(0)).toContainText("匹配到 2 本本地画廊");
    await expect(errors.nth(1)).toContainText("站点页面解析失败");
  });
});
