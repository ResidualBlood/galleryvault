import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures/mock";
import { mockOnlineBackend } from "./fixtures/online/mock";
import { expectNoHorizontalOverflow } from "./support/polish";

const MOCK_FAVCATS = [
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
];

function makeGallery(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    gid: 500000 + id,
    token: `tok${id}abcdef`,
    title: `[Circle ${id}] Sample Gallery Title #${id}`,
    category: id % 2 === 0 ? "doujinshi" : "manga",
    page_count: 24,
    cover_url: null,
    tags: [
      { namespace: "artist", name: `artist_${id}` },
      { namespace: "female", name: "solo" },
    ],
    tag_count: 2,
    uploader: `uploader_${id}`,
    posted_at: "2026-12-01T00:00:00Z",
    file_size: 12 * 1024 * 1024,
    reading_progress: id === 1 ? 0 : 4,
    storage_tier: id === 1 ? "hot" : "cold",
    favorite: false,
    favorite_category: null,
    ...overrides,
  };
}

async function expectQuickbarButtonsHittable(page: Page, cardIndex = 0): Promise<void> {
  const card = page.getByTestId("gallery-card").nth(cardIndex);
  await expect(card).toBeVisible();
  await card.scrollIntoViewIfNeeded();
  await card.hover();
  const quickbar = card.getByTestId("card-quickbar");
  await expect(quickbar).toBeVisible();

  const report = await card.evaluate((cardEl) => {
    const cover = cardEl.querySelector<HTMLElement>(".gallery-card__cover");
    const bar = cardEl.querySelector<HTMLElement>('[data-testid="card-quickbar"]');
    if (!cover || !bar) return { ok: false, reason: "missing cover or quickbar", controls: [] };
    const coverRect = cover.getBoundingClientRect();
    const controls = [...bar.querySelectorAll<HTMLElement>("a, button")].filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 1 && r.height > 1;
    });
    const details = controls.map((el) => {
      const r = el.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      const hitSelf = Boolean(hit && (el === hit || el.contains(hit)));
      const insideCover =
        r.left >= coverRect.left - 1 &&
        r.right <= coverRect.right + 1 &&
        r.top >= coverRect.top - 1 &&
        r.bottom <= coverRect.bottom + 1;
      return {
        testid: el.getAttribute("data-testid") || el.tagName,
        insideCover,
        hitSelf,
        left: Math.round(r.left),
        right: Math.round(r.right),
        coverRight: Math.round(coverRect.right),
      };
    });
    return { ok: details.length > 0, reason: "", controls: details };
  });

  expect(report.ok, report.reason || "expected quickbar controls").toBe(true);
  for (const ctrl of report.controls) {
    expect(
      ctrl.insideCover,
      `${ctrl.testid} clipped outside cover (right=${ctrl.right} > coverRight=${ctrl.coverRight})`,
    ).toBe(true);
    expect(ctrl.hitSelf, `${ctrl.testid} center not hittable via elementFromPoint`).toBe(true);
  }
}

test.describe("@redesign Phase 1 & Phase 2 real-shell regression", () => {
  test("P0-1: GalleryCard quickbar buttons (read/tags/fav/download) are unclipped and hittable at 390, 1280, and 1905", async ({
    page,
  }) => {
    const items = Array.from({ length: 12 }, (_, idx) => makeGallery(idx + 1));
    await page.route("**/api/galleries?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: items.length, page: 1, page_size: 24, items }),
      }),
    );

    for (const vp of [
      { width: 1280, height: 900 },
      { width: 1905, height: 1080 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto("/#/library");
      await expect(page.getByTestId("library-grid")).toBeVisible();
      await expectNoHorizontalOverflow(page);
      await expectQuickbarButtonsHittable(page, 0);
      await expectQuickbarButtonsHittable(page, 1);
    }
  });

  test("P0-1 shared callers: Online, FavoritesList, and History grid cards keep quickbar buttons hittable", async ({
    page,
  }) => {
    await page.addInitScript(() =>
      localStorage.setItem("gv_view_mode", JSON.stringify({ online: "grid", history: "grid" })),
    );
    await mockOnlineBackend(page);
    await page.route("**/api/favorites/0/items?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 1,
          page: 1,
          page_size: 24,
          state: "all",
          items: [
            {
              favcat: 0,
              gid: 600001,
              token: "favtok1",
              title: "Favorite Folder Gallery",
              title_jpn: null,
              url: null,
              gallery_id: 101,
              category: "manga",
              page_count: 20,
              cover_url: null,
              file_size: 8 * 1024 * 1024,
              note: null,
              first_seen_at: "2026-12-01T00:00:00Z",
              is_local: true,
              tags: [{ namespace: "artist", name: "fav_artist" }],
            },
          ],
        }),
      }),
    );
    await page.route("**/api/favorites/categories", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(MOCK_FAVCATS),
      }),
    );
    await page.route("**/api/history?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 1,
          page: 1,
          page_size: 24,
          items: [
            {
              gallery_id: 201,
              gid: 800001,
              title: "History Page One Gallery",
              category: "doujinshi",
              current_page: 0,
              total_pages: 16,
              last_read_at: "2026-12-20T10:00:00Z",
            },
          ],
        }),
      }),
    );

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/favorites/0");
    await expect(page.getByTestId("favlist-view")).toBeVisible();
    await expectQuickbarButtonsHittable(page, 0);

    await page.goto("/#/online");
    await expect(page.getByTestId("online-view")).toBeVisible();
    await expectQuickbarButtonsHittable(page, 0);

    await page.goto("/#/history");
    await expect(page.getByTestId("history-view")).toBeVisible();
    const histCard = page.getByTestId("gallery-card").first();
    await expect(histCard.locator('[data-corner="pages"]')).toContainText("1/16");
    await expect(histCard.locator(".gallery-card__progress")).toBeVisible();
    await expectQuickbarButtonsHittable(page, 0);
  });

  test("P1-1: favorites at 1024/1100/1180/1280 never overflow and keep Check/Backfill & 1280 name column >=120px", async ({
    page,
  }) => {
    await page.route("**/api/favorites/categories", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(MOCK_FAVCATS),
      }),
    );
    await page.route("**/api/favorites/check-status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ running: false, categories: {} }),
      }),
    );

    for (const width of [1024, 1100, 1180, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/#/favorites");
      await expect(page.getByTestId("favorites-kpis")).toBeVisible();
      await expect(page.getByTestId("favorites-table")).toBeVisible();
      await expectNoHorizontalOverflow(page);

      const actionFits = await page.evaluate(() => {
        const vw = window.innerWidth;
        const buttons = [
          ...document.querySelectorAll<HTMLElement>(
            '[data-testid="favcat-check"], [data-testid="favcat-backfill"]',
          ),
        ];
        return buttons.map((el) => {
          const r = el.getBoundingClientRect();
          return {
            testid: el.getAttribute("data-testid"),
            width: Math.round(r.width),
            right: Math.round(r.right),
            vw,
            visible: r.width > 20 && r.right <= vw + 1,
          };
        });
      });
      expect(actionFits.length).toBeGreaterThanOrEqual(4);
      for (const btn of actionFits) {
        expect(
          btn.visible,
          `width=${width} ${btn.testid} clipped (right=${btn.right}, vw=${btn.vw})`,
        ).toBe(true);
      }

      if (width === 1280) {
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
          expect(row.cellWidth).toBeGreaterThanOrEqual(120);
          expect(row.textHeight).toBeLessThanOrEqual(26);
        }
      }
    }
  });

  test("P1-2 & P1-3: BrowseView right scroll arrow enables on load and sticky latest header has opaque background", async ({
    page,
  }) => {
    const historyItems = Array.from({ length: 10 }, (_, idx) => ({
      gallery_id: idx + 1,
      title: `Continue Reading Gallery #${idx + 1}`,
      current_page: 2,
      total_pages: 20,
      last_read_at: "2026-12-20T12:00:00Z",
    }));
    const galleryItems = Array.from({ length: 24 }, (_, idx) => makeGallery(idx + 1));

    await page.route("**/api/history?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: historyItems.length, items: historyItems }),
      }),
    );
    await page.route("**/api/galleries?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: galleryItems.length, page: 1, page_size: 24, items: galleryItems }),
      }),
    );

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/browse");
    await expect(page.getByTestId("continue-reading")).toBeVisible();
    await expect(page.getByTestId("continue-next")).toBeEnabled();

    await page.evaluate(() => window.scrollTo(0, 800));
    await page.waitForTimeout(150);
    const stickyBg = await page.evaluate(() => {
      const head = document.querySelector<HTMLElement>(".browse__latest > .browse__section-head");
      return head ? getComputedStyle(head).backgroundColor : "";
    });
    expect(stickyBg).not.toBe("rgba(0, 0, 0, 0)");
    expect(stickyBg).not.toBe("transparent");
    expect(stickyBg).toMatch(/^rgb\(/);
  });

  test("P1-5: MaintenanceTabs Favorites Duplicates tab keeps Maintenance Center active in sidebar", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/recycle");
    const drawer = page.getByTestId("nav-drawer");
    await expect(drawer.locator('[data-nav="app.nav.maintenance"]')).toHaveAttribute(
      "aria-current",
      "page",
    );

    const favDupTab = page.getByTestId("maintenance-tabs").locator('a[href*="/duplicates/favorites"]');
    await expect(favDupTab).toBeVisible();
    await favDupTab.click();
    await expect(page).toHaveURL(/#\/duplicates\/favorites/);
    await expect(drawer.locator('[data-nav="app.nav.maintenance"]')).toHaveAttribute(
      "aria-current",
      "page",
    );
    await expect(drawer.locator('[data-nav="app.nav.favorites"]')).not.toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/#/favorites/manage");
    await expect(drawer.locator('[data-nav="app.nav.favorites"]')).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  test("P1-6: Random gallery action stays reachable below 840px in BrowseView header and NavSheet", async ({
    page,
  }) => {
    await page.route("**/api/galleries?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: 1, page: 1, page_size: 24, items: [makeGallery(1)] }),
      }),
    );
    await page.route("**/api/history?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: 0, items: [] }),
      }),
    );
    await page.route("**/api/galleries/random*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ id: 42 }),
      }),
    );

    for (const vp of [
      { width: 390, height: 844 },
      { width: 768, height: 900 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto("/#/browse");
      await expect(page.getByTestId("browse-random")).toBeVisible();

      await page.getByTestId("drawer-toggle").click();
      await expect(page.getByTestId("nav-sheet")).toBeVisible();
      await expect(page.getByTestId("sheet-random")).toBeVisible();
      await page.getByTestId("nav-sheet-close").click();
    }
  });

  test("P1-4: UpdatesView renders waiting-for-ingest as neutral info and localizes errors cleanly", async ({
    page,
  }) => {
    await page.route("**/api/updates/status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ detecting: false, counts: { failed: 2, downloading: 1 } }),
      }),
    );
    await page.route("**/api/updates?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 3,
          items: [
            {
              id: 1,
              gallery_id: 10,
              old_gid: 1001,
              new_gid: 2001,
              title: "Waiting Ingest Gallery",
              favcat: 0,
              status: "downloading",
              error_message: "waiting for ingest: downloading gid 2001",
            },
            {
              id: 2,
              gallery_id: 11,
              old_gid: 1002,
              new_gid: 2002,
              title: "Ambiguous Gallery",
              favcat: 0,
              status: "failed",
              error_message: "ambiguous: 2 local galleries match",
            },
            {
              id: 3,
              gallery_id: 12,
              old_gid: 1003,
              new_gid: 140429509,
              title: "GID Digits Gallery",
              favcat: 0,
              status: "failed",
              error_message: "unexpected error for gid 140429509",
            },
          ],
        }),
      }),
    );

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/#/updates?state=all");
    await expect(page.getByTestId("updates-table")).toBeVisible();

    const errors = page.getByTestId("updates-row-error");
    await expect(errors).toHaveCount(3);
    await expect(errors.nth(0)).toHaveAttribute("data-tone", "info");
    await expect(errors.nth(0)).toContainText("等待新版入库，会自动继续");
    await expect(errors.nth(1)).toHaveAttribute("data-tone", "error");
    await expect(errors.nth(1)).toContainText("匹配到 2 本本地画廊");
    await expect(errors.nth(2)).toHaveAttribute("data-tone", "error");
    await expect(errors.nth(2)).toContainText("更新处理失败");
  });

  test("R2 P1: light theme quickbar icons on Library and History cards stay high-contrast (>=10:1) on dark scrim", async ({
    page,
  }) => {
    const items = Array.from({ length: 6 }, (_, idx) => makeGallery(idx + 1));
    await page.route("**/api/galleries?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ total: items.length, page: 1, page_size: 24, items }),
      }),
    );
    await page.route("**/api/history?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 2,
          page: 1,
          page_size: 24,
          items: [
            {
              gallery_id: 201,
              gid: 800001,
              title: "History Contrast Sample #1",
              category: "doujinshi",
              current_page: 2,
              total_pages: 16,
              last_read_at: "2026-12-20T10:00:00Z",
            },
            {
              gallery_id: 202,
              gid: 800002,
              title: "History Contrast Sample #2",
              category: "manga",
              current_page: 0,
              total_pages: 24,
              last_read_at: "2026-12-19T10:00:00Z",
            },
          ],
        }),
      }),
    );

    await page.addInitScript(() => {
      localStorage.setItem("gv_theme", "light");
      localStorage.setItem("gv_view_mode", JSON.stringify({ history: "grid" }));
    });
    await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width: 1280, height: 900 });

    const measureContrastOnWhiteBackdrop = async (selectors: string[]) =>
      page.evaluate((sels) => {
        const parseRgb = (css: string): [number, number, number, number] => {
          const m = css.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/);
          if (!m) return [0, 0, 0, 1];
          return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
        };
        const relLum = (r: number, g: number, b: number) => {
          const ch = (v: number) => {
            const s = v / 255;
            return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
          };
          return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b);
        };
        const bar = document.querySelector<HTMLElement>('[data-testid="card-quickbar"]');
        const barBg = bar ? parseRgb(getComputedStyle(bar).backgroundColor) : [0, 0, 0, 0.78];
        const bgR = barBg[0] * barBg[3] + 255 * (1 - barBg[3]);
        const bgG = barBg[1] * barBg[3] + 255 * (1 - barBg[3]);
        const bgB = barBg[2] * barBg[3] + 255 * (1 - barBg[3]);
        const bgLum = relLum(bgR, bgG, bgB);

        return sels.map((sel) => {
          const el = document.querySelector<HTMLElement>(sel);
          if (!el) return { sel, color: "", ratio: 0 };
          const color = getComputedStyle(el).color;
          const [r, g, b] = parseRgb(color);
          const fgLum = relLum(r, g, b);
          const ratio = (Math.max(fgLum, bgLum) + 0.05) / (Math.min(fgLum, bgLum) + 0.05);
          return { sel, color, ratio: Math.round(ratio * 100) / 100 };
        });
      }, selectors);

    await page.goto("/#/library");
    await expect(page.getByTestId("library-grid")).toBeVisible();
    const libCard = page.getByTestId("gallery-card").first();
    await libCard.hover();
    await expect(libCard.getByTestId("card-quickbar")).toBeVisible();

    const libMetrics = await measureContrastOnWhiteBackdrop([
      '[data-testid="card-quickbar"] [data-testid="card-tags-trigger"]',
      '[data-testid="card-quickbar"] [data-testid="fav-heart"]',
      '[data-testid="card-quickbar"] .dl__icon',
    ]);
    for (const m of libMetrics) {
      expect(m.ratio, `${m.sel} (${m.color}) contrast must be >= 10:1 on quickbar scrim`).toBeGreaterThanOrEqual(
        10,
      );
    }

    await page.goto("/#/history");
    await expect(page.getByTestId("history-view")).toBeVisible();
    const histCard = page.getByTestId("gallery-card").first();
    await histCard.hover();
    await expect(histCard.getByTestId("card-quickbar")).toBeVisible();

    const histMetrics = await measureContrastOnWhiteBackdrop([
      '[data-testid="card-quickbar"] [data-testid="history-open-row"]',
      '[data-testid="card-quickbar"] [data-testid="history-reset-row"]',
    ]);
    for (const m of histMetrics) {
      expect(m.ratio, `${m.sel} (${m.color}) contrast must be >= 10:1 on quickbar scrim`).toBeGreaterThanOrEqual(
        10,
      );
    }
  });

  test("favorites rows never overlap controls or overflow across 1280/1440/1920/390 in zh and en", async ({
    page,
  }) => {
    const categories = [
      ...MOCK_FAVCATS,
      {
        favcat: 2,
        name: "已同步画集",
        cloud_count: 120,
        local_count: 120,
        cloud_size: 12 * 1024 * 1024 * 1024,
        local_size: 12 * 1024 * 1024 * 1024,
        enabled: true,
        mode: "incremental",
        poll_interval_minutes: 720,
      },
    ];
    await page.route("**/api/favorites/categories", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(categories),
      }),
    );
    await page.route("**/api/favorites/check-status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ running: false, categories: {} }),
      }),
    );

    const viewports = [
      { width: 1280, height: 900 },
      { width: 1440, height: 900 },
      { width: 1920, height: 1080 },
      { width: 390, height: 844 },
    ];

    for (const lang of ["zh", "en"] as const) {
      for (const vp of viewports) {
        await page.setViewportSize(vp);
        await page.addInitScript((value) => {
          localStorage.setItem("gv_lang", value);
        }, lang);
        await page.goto("/#/favorites");
        await page.evaluate((value) => {
          localStorage.setItem("gv_lang", value);
        }, lang);
        await page.reload();
        await expect(page.getByTestId("favorites-table")).toBeVisible();
        await expectNoHorizontalOverflow(page);

        const collisions = await page.evaluate(() => {
          const rows = [...document.querySelectorAll<HTMLElement>('[data-testid="favcat-row"]')];
          const found: string[] = [];
          const selectors = [
            ".favcats__cell--name",
            ".favcats__cell--count",
            ".favcats__cell--size",
            '[data-testid="favcat-toggle"]',
            '[data-testid="favcat-mode"]',
            '[data-testid="favcat-interval-value"]',
            '[data-testid="favcat-interval-unit"]',
            '[data-testid="favcat-check"]',
            '[data-testid="favcat-backfill"]',
          ];
          for (let rowIndex = 0; rowIndex < rows.length; rowIndex += 1) {
            const row = rows[rowIndex];
            const rowRect = row.getBoundingClientRect();
            const boxes = selectors
              .map((sel) => {
                const el = row.querySelector<HTMLElement>(sel);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                if (r.width <= 1 || r.height <= 1) return null;
                return { sel, r };
              })
              .filter((item): item is { sel: string; r: DOMRect } => item !== null);

            for (const box of boxes) {
              if (box.r.left < rowRect.left - 1 || box.r.right > rowRect.right + 1) {
                found.push(
                  `row ${rowIndex} ${box.sel} overflows row (${Math.round(box.r.left)}..${Math.round(box.r.right)} vs ${Math.round(rowRect.left)}..${Math.round(rowRect.right)})`,
                );
              }
            }
            for (let i = 0; i < boxes.length; i += 1) {
              for (let j = i + 1; j < boxes.length; j += 1) {
                const a = boxes[i];
                const b = boxes[j];
                const ox = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
                const oy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
                if (ox > 1 && oy > 1) {
                  found.push(
                    `row ${rowIndex} ${a.sel} overlaps ${b.sel} (${Math.round(ox)}x${Math.round(oy)})`,
                  );
                }
              }
            }
          }
          return found;
        });

        expect(collisions, `lang=${lang} vp=${vp.width}x${vp.height}`).toEqual([]);

        if (vp.width >= 1280) {
          const alignment = await page.evaluate(() => {
            const rows = [...document.querySelectorAll<HTMLElement>('[data-testid="favcat-row"]')];
            const cols = [".favcats__cell--count", ".favcats__cell--mode", ".favcats__cell--interval"];
            return cols.map((sel) => {
              const lefts = rows
                .map((row) => row.querySelector<HTMLElement>(sel)?.getBoundingClientRect().left ?? 0)
                .map((value) => Math.round(value));
              return { sel, spread: Math.max(...lefts) - Math.min(...lefts) };
            });
          });
          for (const col of alignment) {
            expect(col.spread, `lang=${lang} vp=${vp.width} ${col.sel}`).toBeLessThanOrEqual(1);
          }
        }
      }
    }
  });
});
