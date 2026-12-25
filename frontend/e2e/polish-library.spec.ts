import { mkdirSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures/mock";
import { installLibraryMock, type LibraryMockState } from "./fixtures/library/seed";
import {
  expectControlHeights,
  expectNoGlyphIcons,
  expectNoHorizontalOverflow,
  expectRowsAligned,
  expectTagChipsReadable,
  shotMatrix,
  watchCsp,
} from "./support/polish";

const SHOTS = process.env.GV_SHOTS || join(process.cwd(), "test-results/shots");

test.beforeAll(() => {
  mkdirSync(SHOTS, { recursive: true });
});


async function openLibrary(
  page: Page,
  options: { total?: number; mode?: "grid" | "list" | "table"; url?: string } = {},
): Promise<LibraryMockState> {
  const state = await installLibraryMock(page, { total: options.total ?? 24 });
  await page.goto(options.url ?? "/#/library");
  await expect(page.getByTestId("library-view")).toBeVisible();
  await expect(page.getByTestId("library-grid")).toBeVisible({ timeout: 20_000 });
  if (options.mode) {
    await page.evaluate(
      (mode) => localStorage.setItem("gv_view_mode", JSON.stringify({ library: mode })),
      options.mode,
    );
    await page.reload();
    await expect(page.getByTestId("library-grid")).toBeVisible({ timeout: 20_000 });
  }
  return state;
}

async function firstCardTop(page: Page): Promise<number> {
  const box = await page.getByTestId("gallery-card").first().boundingBox();
  expect(box).toBeTruthy();
  return Math.round(box!.y);
}

async function rowTops(page: Page, selector: string): Promise<number[]> {
  return page.evaluate((sel) => {
    const row = document.querySelector(sel);
    if (!row) return [];
    return [...row.querySelectorAll("button, input, select")]
      .filter((node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 1 && rect.height > 1 && style.visibility !== "hidden";
      })
      .map((node) => Math.round(node.getBoundingClientRect().top * 10) / 10);
  }, selector);
}

test("@polish-library toolbar and panel use one control step and aligned rows", async ({
  page,
}) => {
  const csp = watchCsp(page);
  await openLibrary(page, { total: 24 });

  await expectNoGlyphIcons(page, { selector: "[data-testid='library-view']" });
  await expectNoGlyphIcons(page, { selector: "[data-testid='library-toolbar']" });

  const toolbar = page.getByTestId("library-toolbar");
  await expectControlHeights(toolbar.locator("button, input"), 40);
  await expectRowsAligned(page, {
    rowSelector: "[data-testid='library-toolbar']",
    requireRows: true,
    tolerance: 1,
  });

  const tops = await rowTops(page, "[data-testid='library-toolbar']");
  expect(tops.length).toBeGreaterThanOrEqual(4);
  expect(Math.max(...tops) - Math.min(...tops)).toBeLessThanOrEqual(1);

  expect(await firstCardTop(page)).toBeLessThan(450);

  await page.getByTestId("advanced-toggle").click();
  const panel = page.getByTestId("advanced-filters");
  await expect(panel).toBeVisible();
  await expectControlHeights(panel.locator("button, input, select"), 40);
  const panelTops = await rowTops(page, "[data-testid='advanced-filters']");
  expect(panelTops.length).toBeGreaterThan(6);
  await expect(page.getByTestId("filtered-delete")).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.getByTestId("library-grid")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId("library-filter-sheet")).toHaveCount(0);
  await expectNoHorizontalOverflow(page);
  expect(await firstCardTop(page)).toBeLessThan(422);

  expect(csp).toEqual([]);
});

test("@polish-library filter button badge equals the active condition count", async ({
  page,
}) => {
  await openLibrary(page, { total: 12 });
  await page.getByTestId("advanced-toggle").click();
  const panel = page.getByTestId("advanced-filters");
  await expect(panel).toBeVisible();

  await expect(page.getByTestId("gv-filter-badge")).toHaveCount(0);

  await panel.getByTestId("category-filter").locator("select").selectOption("manga");
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(1);
  await expect(page.getByTestId("gv-filter-badge")).toHaveText("1");
  await expect(page).toHaveURL(/category=manga/);

  await panel.getByTestId("page-min").locator("input").fill("20");
  await panel.getByTestId("page-min").locator("input").blur();
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(2);
  await expect(page.getByTestId("gv-filter-badge")).toHaveText("2");
  await expect(page).toHaveURL(/page_min=20/);

  await page.getByTestId("active-filter-chip").first().click();
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(1);
  await expect(page.getByTestId("gv-filter-badge")).toHaveText("1");
  await expect(page).not.toHaveURL(/category=manga/);
});

test("@polish-library view mode is per page, survives reload and falls back at 390", async ({
  page,
}) => {
  const state = await openLibrary(page, { total: 24 });
  const toggle = page.getByTestId("view-mode-toggle");
  await expect(toggle.locator('[data-view-mode="grid"]')).toHaveAttribute("aria-pressed", "true");

  await toggle.locator('[data-view-mode="list"]').click();
  await expect(page.getByTestId("gallery-list-row").first()).toBeVisible();
  await expect(page.getByTestId("library-grid")).toHaveAttribute("data-variant", "list");

  await toggle.locator('[data-view-mode="table"]').click();
  const tableRow = page.getByTestId("gallery-table-row").first();
  await expect(tableRow).toBeVisible();
  await expect(page.getByTestId("library-grid")).toHaveAttribute("data-variant", "table");
  expect(await tableRow.locator(".tag-list .tag-chip").count()).toBeLessThanOrEqual(3);
  await expect(tableRow.getByTestId("tag-more")).toHaveText("+2");

  await page.reload();
  await expect(page.getByTestId("gallery-table-row").first()).toBeVisible({ timeout: 20_000 });

  expect(state.requests.length).toBeGreaterThan(0);
  for (const request of state.requests) {
    expect(request.get("tags_limit")).toBe("0");
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.getByTestId("gallery-list-row").first()).toBeVisible({ timeout: 20_000 });
  await expect(toggle.locator('[data-view-mode="table"]')).toHaveCount(0);
  expect(
    await page.evaluate(() => JSON.parse(localStorage.getItem("gv_view_mode") ?? "{}").library),
  ).toBe("table");

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.reload();
  await expect(page.getByTestId("gallery-table-row").first()).toBeVisible({ timeout: 20_000 });
});

test("@polish-library list tags are translated, clickable and cap at 4 + N", async ({
  page,
}) => {
  const state = await openLibrary(page, { total: 12, mode: "list" });
  const row = page.getByTestId("gallery-list-row").first();
  await expect(row).toBeVisible();

  const chips = row.locator(".tag-list .tag-chip");
  expect(await chips.count()).toBe(4);
  await expect(row.getByTestId("tag-more")).toHaveText("+1");

  const firstChip = chips.first();
  const zhText = (await firstChip.innerText()).trim();
  expect(zhText.length).toBeGreaterThan(0);

  await firstChip.click();
  await expect(page).toHaveURL(/#\/library\?/);
  const url = new URL(page.url());
  expect(url.hash).toContain("tags=female");
  expect(url.hash).toContain("tag_mode=and");
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(1);
  await expect(page.getByTestId("gv-filter-badge")).toHaveText("1");

  const secondRow = page.getByTestId("gallery-list-row").first();
  await expect(secondRow).toBeVisible({ timeout: 20_000 });
  const secondChip = secondRow.locator(".tag-list .tag-chip").nth(1);
  await secondChip.click();
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(2);
  await expect(page.getByTestId("gv-filter-badge")).toHaveText("2");
  const last = state.requests.at(-1);
  expect(last?.get("tags")).toContain("female:");
  expect(last?.get("tags")).toContain("male:");
  expect(last?.get("tag_mode")).toBe("and");

  const before = state.requests.length;
  const chip = page.getByTestId("active-filter-chip").first();
  const beforeText = (await chip.innerText()).trim();
  await page.getByTestId("lang-toggle").click();
  const afterText = (await page.getByTestId("active-filter-chip").first().innerText()).trim();
  expect(afterText).not.toBe(beforeText);
  expect(state.requests.length).toBe(before);

  await page.getByTestId("active-filter-chip").first().click();
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(1);
  await expect
    .poll(() => state.requests.at(-1)?.get("tags") ?? "", { timeout: 10_000 })
    .not.toContain("female:");
});

test("@polish-library grid tags open via bottom quickbar trigger without covering artwork (LB-12)", async ({ page }) => {
  await openLibrary(page, { total: 12 });
  const card = page.getByTestId("gallery-card").first();
  await expect(card).toBeVisible();
  await expect(card.getByTestId("tag-list")).toHaveCount(0);

  await card.hover();
  await expect(card.getByTestId("card-quickbar")).toBeVisible();
  await card.getByTestId("card-tags-trigger").click();
  const sheet = page.getByTestId("card-tag-sheet");
  await expect(sheet).toBeVisible();
  expect(await sheet.locator(".tag-chip").count()).toBeGreaterThan(0);
  await expectTagChipsReadable(sheet.locator(".tag-chip"));
});

test("@polish-library card corners never overlap and actions stay off the title", async ({
  page,
}) => {
  await openLibrary(page, { total: 12 });

  await page.getByTestId("library-card").first().hover();
  const corners = await page
    .getByTestId("gallery-card")
    .first()
    .locator("[data-corner]")
    .evaluateAll((nodes) =>
      nodes
        .map((node) => {
          const rect = node.getBoundingClientRect();
          return {
            name: node.getAttribute("data-corner") ?? "",
            x: rect.x,
            y: rect.y,
            w: rect.width,
            h: rect.height,
          };
        })
        .filter((box) => box.w > 0 && box.h > 0),
    );
  expect(corners.length).toBeGreaterThanOrEqual(3);
  for (let i = 0; i < corners.length; i += 1) {
    for (let j = i + 1; j < corners.length; j += 1) {
      const a = corners[i];
      const b = corners[j];
      const overlapX = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
      const overlapY = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
      expect(
        overlapX > 1 && overlapY > 1,
        `corners ${a.name} and ${b.name} overlap (${overlapX}x${overlapY})`,
      ).toBe(false);
    }
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.getByTestId("library-grid")).toBeVisible({ timeout: 20_000 });
  await expectNoHorizontalOverflow(page);
  const card = page.getByTestId("gallery-card").first();
  const title = card.locator(".gallery-card__title");
  const actions = card.locator(".gallery-card__actions");
  if ((await actions.count()) > 0) {
    const titleBox = await title.boundingBox();
    const actionBox = await actions.boundingBox();
    expect(titleBox && actionBox).toBeTruthy();
    expect(actionBox!.y + actionBox!.height).toBeLessThanOrEqual(titleBox!.y + 1);
  }
  await expect(title).toBeVisible();
});

test("@polish-library selection bar only exists while something is selected", async ({
  page,
}) => {
  await openLibrary(page, { total: 12 });

  await expect(page.getByTestId("gv-selection-bar")).toHaveCount(0);

  const cards = page.getByTestId("library-card");
  await cards.nth(0).locator('input[type="checkbox"]').check();
  await expect(page.getByTestId("gv-selection-bar")).toBeVisible();
  await expect(page.getByTestId("gv-selection-bar")).toContainText("1");
  await expect(page.getByTestId("batch-favorite")).toBeVisible();
  await expect(page.getByTestId("add-to-list")).toBeVisible();
  await expect(page.getByTestId("batch-delete")).toBeVisible();

  await cards.nth(1).locator('input[type="checkbox"]').check();
  await expect(page.getByTestId("gv-selection-bar")).toContainText("2");
  await page.screenshot({ path: join(SHOTS, "library-selection-dark-1280.png") });

  await page.getByTestId("gv-selection-clear").click();
  await expect(page.getByTestId("gv-selection-bar")).toHaveCount(0);
});

test("@polish-library table header sorting maps to order_by", async ({ page }) => {
  const state = await openLibrary(page, { total: 24, mode: "table" });
  const header = page.locator('[data-column="size"]');
  await expect(header).toHaveAttribute("aria-sort", "none");
  await header.locator("button").click();
  await expect(header).toHaveAttribute("aria-sort", "descending");
  await expect
    .poll(() => state.requests.at(-1)?.get("order_by"), { timeout: 10_000 })
    .toBe("file_size_desc");
  await expect(page).toHaveURL(/order_by=file_size_desc/);
});

test("@polish-library empty result keeps the table header and an exit", async ({ page }) => {
  await installLibraryMock(page, { total: 0 });
  await page.addInitScript(() =>
    localStorage.setItem("gv_view_mode", JSON.stringify({ library: "table" })),
  );
  await page.goto("/#/library?page_min=10");
  await expect(page.getByTestId("library-empty")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('[data-column="title"]')).toBeVisible();
  await expect(page.getByTestId("advanced-filters")).toBeVisible();
  await page.getByTestId("library-clear-filters").click();
  await expect(page.getByTestId("active-filter-chip")).toHaveCount(0);
});

test("@polish-library card footer never clips uploader into a one-letter stump at 1440", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openLibrary(page, { total: 24 });

  const metrics = await page.evaluate(() => {
    const cards = [...document.querySelectorAll<HTMLElement>('[data-testid="gallery-card"]')].slice(
      0,
      7,
    );
    return cards.map((card) => {
      const name = card.querySelector<HTMLElement>(".gallery-card__meta-name");
      const facts = card.querySelector<HTMLElement>(".gallery-card__meta-facts");
      const nameStyle = name ? getComputedStyle(name) : null;
      const nameRect = name ? name.getBoundingClientRect() : null;
      const factsRect = facts ? facts.getBoundingClientRect() : null;
      const visible = Boolean(
        name &&
          nameStyle &&
          nameStyle.display !== "none" &&
          nameStyle.visibility !== "hidden" &&
          nameRect &&
          nameRect.width > 0 &&
          nameRect.height > 0,
      );
      const overlapX =
        visible && nameRect && factsRect
          ? Math.min(nameRect.right, factsRect.right) - Math.max(nameRect.left, factsRect.left)
          : 0;
      return {
        visible,
        nameWidth: nameRect ? Math.round(nameRect.width) : 0,
        factsWidth: factsRect ? Math.round(factsRect.width) : 0,
        overlapX: Math.round(overlapX),
      };
    });
  });

  expect(metrics.length).toBeGreaterThan(0);
  for (const item of metrics) {
    expect(item.factsWidth).toBeGreaterThan(40);
    expect(item.overlapX).toBeLessThanOrEqual(0);
    if (item.visible) {
      expect(item.nameWidth).toBeGreaterThanOrEqual(48);
    }
  }
});

test("@polish-library four-variant screenshots", async ({ page }) => {
  await openLibrary(page, { total: 24 });
  await shotMatrix(page, "library-grid", { fullPage: false });

  const panelUrl = new URL(page.url());
  panelUrl.hash = "#/library?page_min=1";
  await page.goto(panelUrl.toString());
  await expect(page.getByTestId("advanced-filters")).toBeVisible({ timeout: 20_000 });
  await shotMatrix(page, "library-panel", { url: page.url(), fullPage: false });

  await page.goto("/#/library");
  await page.evaluate(() =>
    localStorage.setItem("gv_view_mode", JSON.stringify({ library: "list" })),
  );
  await page.reload();
  await expect(page.getByTestId("gallery-list-row").first()).toBeVisible({ timeout: 20_000 });
  await shotMatrix(page, "library-list", { fullPage: false });

  await page.evaluate(() =>
    localStorage.setItem("gv_view_mode", JSON.stringify({ library: "table" })),
  );
  await page.reload();
  await expect(page.getByTestId("gallery-table-row").first()).toBeVisible({ timeout: 20_000 });
  await shotMatrix(page, "library-table", { fullPage: false });
});
