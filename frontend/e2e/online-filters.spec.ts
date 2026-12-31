import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { createDownloadBatchEp } from "../src/api/downloads";
import { ehSearchEp } from "../src/api/eh";
import { mockOnlineBackend } from "./fixtures/online/mock";
import { expectNoHorizontalOverflow, watchCsp } from "./support/polish";

const SHOTS = process.env.GV_SHOTS || join(process.cwd(), "test-results/shots");
const COVER = "https://ehgt.org/aa/bb/cover.svg";

function item(gid: number, day: string, extra: Record<string, unknown> = {}) {
  return {
    gid,
    token: `tok${gid}`,
    title: `Fixture gallery ${gid}`,
    category: "manga",
    pages: 40,
    rating: 4.5,
    thumb: COVER,
    tags: [],
    posted_text: `${day} 12:00`,
    uploader: "Two Words",
    ...extra,
  };
}

async function mockSearch(
  page: Page,
  reply: (query: URLSearchParams) => unknown,
): Promise<URLSearchParams[]> {
  const seen: URLSearchParams[] = [];
  await mockOnlineBackend(page);
  await page.route(`**${ehSearchEp.path}*`, async (route) => {
    const query = new URL(route.request().url()).searchParams;
    seen.push(query);
    await route.fulfill({ json: reply(query) });
  });
  return seen;
}

const many = () => ({
  state: "ok",
  next: null,
  items: Array.from({ length: 30 }, (_, index) =>
    item(1000 + index, "2020-03-10", { in_library: index === 0 }),
  ),
});

test.beforeAll(() => {
  mkdirSync(SHOTS, { recursive: true });
});

test.describe("online search filters @online", () => {
  test("pages and uploader reach the request", async ({ page }) => {
    const csp = watchCsp(page);
    const seen = await mockSearch(page, many);
    await page.goto("/#/online");
    await page.getByTestId("online-min-pages").locator("input").fill("20");
    await page.getByTestId("online-max-pages").locator("input").fill("60");
    await page.getByTestId("online-extra-apply").click();
    await expect(page).toHaveURL(/min_pages=20&max_pages=60/);

    await page.getByTestId("online-row-uploader").first().click();
    await expect(page.getByTestId("online-search").locator("input")).toHaveValue(
      'uploader:"Two Words"',
    );
    await expect.poll(() => seen.at(-1)?.get("q")).toBe('uploader:"Two Words"');
    expect(seen.at(-1)?.get("min_pages")).toBe("20");
    await expect(page.getByTestId("online-uploader").locator("input")).toHaveValue("Two Words");
    expect(csp).toEqual([]);
  });

  test("date range seeks, hides outside days and reports an empty result", async ({ page }) => {
    const seen = await mockSearch(page, (query) => {
      if (query.get("seek")) {
        return {
          state: "ok",
          next: "8",
          items: [item(2, "2020-03-11"), item(3, "2020-03-10"), item(4, "2020-03-05")],
        };
      }
      if (query.get("next")) return { state: "ok", next: "7", items: [item(5, "2020-03-04")] };
      return { state: "ok", next: "9", items: [item(1, "2021-01-01")] };
    });
    await page.goto("/#/online?from=2020-03-05&to=2020-03-10");
    await expect(page.getByTestId("online-grid")).toHaveAttribute("data-loaded", "2");
    expect(seen[1].get("seek")).toBe("2020-03-10");
    await expect(page.getByTestId("online-pager")).toHaveCount(0);

    await page.goto("/#/online?from=2020-03-06&to=2020-03-08");
    await expect(page.getByTestId("online-range-empty")).toBeVisible();

    const before = seen.length;
    await page.goto("/#/online?from=2020-03-09&to=2020-03-01");
    await expect(page.getByTestId("online-extra-error")).toBeVisible();
    expect(seen.length).toBe(before);
  });

  test("manual mode from settings loads only on click", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("gv_online_auto_load", "0"));
    const seen = await mockSearch(page, (query) =>
      query.get("next")
        ? { state: "ok", next: null, items: [item(2, "2020-03-10")] }
        : { state: "ok", next: "9", items: [item(1, "2020-03-10")] },
    );
    await page.goto("/#/online");
    const more = page.getByTestId("grid-load-more");
    await expect(more).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.waitForTimeout(500);
    expect(seen.length).toBe(1);
    await more.click();
    await expect(page.getByTestId("online-grid")).toHaveAttribute("data-loaded", "2");
  });

  for (const size of [
    { name: "desktop", width: 1280, height: 900 },
    { name: "mobile", width: 390, height: 844 },
  ]) {
    test(`select all and batch confirmation on ${size.name}`, async ({ page }) => {
      await page.setViewportSize(size);
      await mockSearch(page, many);
      const batches: number[] = [];
      await page.route(`**${createDownloadBatchEp.path}`, async (route) => {
        const items = route.request().postDataJSON().items as Array<{ gid: number }>;
        batches.push(items.length);
        await route.fulfill({
          json: {
            queued: items.length,
            items: items.map(({ gid }) => ({ gid, status: "queued" })),
          },
        });
      });
      await page.goto("/#/online?min_pages=20&max_pages=60");
      await expect(page.getByTestId("online-select-all")).toContainText("29");
      await expectNoHorizontalOverflow(page);
      await page.screenshot({ path: join(SHOTS, `online-filters-${size.name}.png`) });
      await page.getByTestId("online-select-all").click();
      await page.getByTestId("online-batch-download").click();
      await expect(page.getByTestId("online-batch-download-dialog")).toBeVisible();
      await page.screenshot({ path: join(SHOTS, `online-batch-confirm-${size.name}.png`) });
      await page.getByTestId("online-batch-download-confirm").click();
      await expect.poll(() => batches).toEqual([25, 4]);

      await page.goto("/#/online?list=popular");
      await expect(page.getByTestId("online-extra-unsupported")).toBeVisible();
      await page.screenshot({ path: join(SHOTS, `online-filters-popular-${size.name}.png`) });
    });
  }
});
