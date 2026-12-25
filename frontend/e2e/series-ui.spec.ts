/* eslint-disable no-restricted-syntax */
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import type { Page, Route } from "@playwright/test";
import { expect, test } from "./fixtures/mock";
import { expectNoHorizontalOverflow, watchCsp } from "./support/polish";

const SHOTS = process.env.GV_SHOTS || "/tmp/gv-shots/gv-series-ui";

const COVER_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="400">' +
  '<rect width="300" height="400" fill="#3a4556"/>' +
  '<rect x="24" y="24" width="252" height="352" rx="12" fill="#516078"/>' +
  "</svg>";

interface MockMember {
  id: number | null;
  gallery_id: number | null;
  is_local: boolean;
  gid: number | null;
  favcat: number | null;
  token: string | null;
  url: string | null;
  title: string;
  category: string;
  page_count: number;
  posted_at: string | null;
  cover_url: string | null;
  source: string;
  tags: Array<{ namespace: string; name: string; display: string }>;
  tag_count: number;
}

interface MockSeries {
  id: number;
  name: string;
  match_key: string | null;
  name_manual: boolean;
  category: "comics" | "other";
  updated_at: string;
  members: MockMember[];
}

function buildSyntheticSeries(): MockSeries[] {
  const list: MockSeries[] = [];
  for (let i = 1; i <= 30; i += 1) {
    const isOther = i % 5 === 0;
    const memberCount = i === 2 ? 28 : 2 + (i % 7);
    const members: MockMember[] = [];
    for (let m = 1; m <= memberCount; m += 1) {
      const isLocal = m % 3 !== 0;
      const localId = i * 100 + m;
      const gid = 800000 + localId;
      members.push({
        id: isLocal ? localId : null,
        gallery_id: isLocal ? localId : null,
        is_local: isLocal,
        gid,
        favcat: isLocal ? null : 1,
        token: `tok-${gid}`,
        url: `https://e-hentai.org/g/${gid}/tok-${gid}/`,
        title: `Synthetic Anthology ${String(i).padStart(2, "0")} Vol.${m}`,
        category: isOther ? "artistcg" : m % 2 === 0 ? "manga" : "doujinshi",
        page_count: 20 + m,
        posted_at: new Date(Date.UTC(2025, 0, m)).toISOString(),
        cover_url: isLocal
          ? `/api/galleries/${localId}/thumb/0`
          : `/api/favorites/cover?gid=${gid}&token=tok-${gid}`,
        source: m === 1 ? "auto" : "manual",
        tags: [{ namespace: "artist", name: `creator-${i}`, display: `作者${i}` }],
        tag_count: 1,
      });
    }
    list.push({
      id: i,
      name:
        i === 2
          ? "Crimson Harbor Omnibus"
          : i === 3 || i === 7
            ? "Twin Lantern"
            : `Synthetic Series ${String(i).padStart(2, "0")}`,
      match_key: i % 2 === 0 ? `s::synth::${i}` : null,
      name_manual: i % 2 !== 0,
      category: isOther ? "other" : "comics",
      updated_at: new Date(Date.UTC(2026, 0, i)).toISOString(),
      members,
    });
  }
  return list;
}

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function installSeriesUiMock(page: Page) {
  const seriesStore = buildSyntheticSeries();
  const calls = {
    renames: [] as Array<{ id: number; name: string }>,
    adds: [] as Array<{ id: number; gids: number[] }>,
    localRemovals: [] as Array<{ id: number; gallery_ids: number[]; gids: number[] }>,
    cloudRemovals: [] as Array<{ id: number; gids: number[] }>,
    deletes: [] as number[],
  };

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    const body = (() => {
      try {
        return req.postDataJSON();
      } catch {
        return null;
      }
    })() as Record<string, unknown> | null;

    if (
      (path.includes("/thumb/") || path === "/api/favorites/cover") &&
      method === "GET"
    ) {
      await route.fulfill({
        status: 200,
        contentType: "image/svg+xml",
        body: COVER_SVG,
      });
      return;
    }

    if (path === "/api/series" && method === "GET") {
      const pageNum = Math.max(1, Number(url.searchParams.get("page") || "1"));
      const pageSize = Math.max(1, Number(url.searchParams.get("page_size") || "24"));
      const q = (url.searchParams.get("q") || "").trim().toLowerCase();
      const category = url.searchParams.get("category") || "comics";
      const sort = url.searchParams.get("sort") || "updated";

      let rows = seriesStore.filter((item) => {
        if (q && !item.name.toLowerCase().includes(q)) return false;
        if (category === "comics") return item.category === "comics";
        if (category === "other") return item.category === "other";
        return true;
      });
      if (sort === "count") {
        rows = [...rows].sort((a, b) => b.members.length - a.members.length || b.id - a.id);
      } else if (sort === "name") {
        rows = [...rows].sort((a, b) => a.name.localeCompare(b.name));
      } else {
        rows = [...rows].sort((a, b) => b.updated_at.localeCompare(a.updated_at) || b.id - a.id);
      }

      const start = (pageNum - 1) * pageSize;
      const items = rows.slice(start, start + pageSize).map((item) => {
        const localCount = item.members.filter((m) => m.is_local).length;
        return {
          id: item.id,
          name: item.name,
          match_key: item.match_key,
          name_manual: item.name_manual,
          author:
            seriesStore.filter((other) => other.name === item.name).length > 1
              ? `Maker ${item.id}`
              : null,
          count: item.members.length,
          local_count: localCount,
          cloud_count: item.members.length - localCount,
          cover_url: item.members[0]?.cover_url ?? null,
          created_at: item.updated_at,
          updated_at: item.updated_at,
        };
      });
      await json(route, { items, total: rows.length, page: pageNum, page_size: pageSize });
      return;
    }

    if (path === "/api/series/tombstones" && method === "GET") {
      await json(route, []);
      return;
    }

    const detailMatch = path.match(/^\/api\/series\/(\d+)$/);
    if (detailMatch && method === "GET") {
      const id = Number(detailMatch[1]);
      const found = seriesStore.find((item) => item.id === id);
      if (!found) {
        await json(route, { detail: "series not found" }, 404);
        return;
      }
      const pageNum = Math.max(1, Number(url.searchParams.get("page") || "1"));
      const pageSize = Math.max(1, Number(url.searchParams.get("page_size") || "24"));
      const start = (pageNum - 1) * pageSize;
      const localCount = found.members.filter((m) => m.is_local).length;
      await json(route, {
        id: found.id,
        name: found.name,
        match_key: found.match_key,
        name_manual: found.name_manual,
        count: found.members.length,
        local_count: localCount,
        cloud_count: found.members.length - localCount,
        cover_url: found.members[0]?.cover_url ?? null,
        created_at: found.updated_at,
        updated_at: found.updated_at,
        total: found.members.length,
        page: pageNum,
        page_size: pageSize,
        galleries: found.members.slice(start, start + pageSize),
      });
      return;
    }

    if (detailMatch && method === "PATCH") {
      const id = Number(detailMatch[1]);
      const name = String(body?.name ?? "").trim();
      calls.renames.push({ id, name });
      const found = seriesStore.find((item) => item.id === id);
      if (found) found.name = name;
      await json(route, { id, name, name_manual: true });
      return;
    }

    if (detailMatch && method === "DELETE") {
      const id = Number(detailMatch[1]);
      calls.deletes.push(id);
      const idx = seriesStore.findIndex((item) => item.id === id);
      if (idx >= 0) seriesStore.splice(idx, 1);
      await json(route, { deleted: true, id, tombstoned: false });
      return;
    }

    const candMatch = path.match(/^\/api\/series\/(\d+)\/cloud-candidates$/);
    if (candMatch && method === "GET") {
      await json(route, {
        items: [
          { gid: 910001, title: "Candidate Volume Bonus", token: "tok-c1", favcat: 1 },
        ],
      });
      return;
    }

    const addCloudMatch = path.match(/^\/api\/series\/(\d+)\/cloud-items$/);
    if (addCloudMatch && method === "POST") {
      const id = Number(addCloudMatch[1]);
      const gids = (body?.gids as number[]) ?? [];
      calls.adds.push({ id, gids });
      const found = seriesStore.find((item) => item.id === id);
      if (found) {
        for (const gid of gids) {
          found.members.push({
            id: null,
            gallery_id: null,
            is_local: false,
            gid,
            favcat: 1,
            token: `tok-${gid}`,
            url: `https://e-hentai.org/g/${gid}/tok-${gid}/`,
            title: `Added Cloud Vol.${found.members.length + 1}`,
            category: "doujinshi",
            page_count: 16,
            posted_at: new Date(Date.UTC(2026, 1, 1)).toISOString(),
            cover_url: `/api/favorites/cover?gid=${gid}&token=tok-${gid}`,
            source: "manual",
            tags: [],
            tag_count: 0,
          });
        }
      }
      await json(route, { id, added_local: 0, added_cloud: gids.length, skipped: 0 });
      return;
    }

    const rmLocalMatch = path.match(/^\/api\/series\/(\d+)\/items\/remove$/);
    if (rmLocalMatch && method === "POST") {
      const id = Number(rmLocalMatch[1]);
      const galleryIds = (body?.gallery_ids as number[]) ?? [];
      const gids = (body?.gids as number[]) ?? [];
      calls.localRemovals.push({ id, gallery_ids: galleryIds, gids });
      const found = seriesStore.find((item) => item.id === id);
      let removed = 0;
      if (found) {
        const before = found.members.length;
        found.members = found.members.filter(
          (m) =>
            !(m.is_local && m.gallery_id && galleryIds.includes(m.gallery_id)) &&
            !(m.is_local && m.gid && gids.includes(m.gid)),
        );
        removed = before - found.members.length;
      }
      await json(route, { id, removed });
      return;
    }

    const rmCloudMatch = path.match(/^\/api\/series\/(\d+)\/cloud-items\/remove$/);
    if (rmCloudMatch && method === "POST") {
      const id = Number(rmCloudMatch[1]);
      const gids = (body?.gids as number[]) ?? [];
      calls.cloudRemovals.push({ id, gids });
      const found = seriesStore.find((item) => item.id === id);
      let removed = 0;
      if (found) {
        const before = found.members.length;
        found.members = found.members.filter(
          (m) => !(!m.is_local && m.gid && gids.includes(m.gid)),
        );
        removed = before - found.members.length;
      }
      await json(route, { id, removed });
      return;
    }

    if (path === "/api/galleries/201" && method === "GET") {
      await json(route, {
        id: 201,
        gid: 800201,
        token: "tok-800201",
        title: "Synthetic Anthology 02 Vol.1",
        category: "doujinshi",
        page_count: 21,
        posted_at: "2025-01-01T00:00:00Z",
        tags: [],
        series: { id: 2, name: "Crimson Harbor Omnibus" },
        pages: [],
      });
      return;
    }

    if (path === "/api/galleries/201/progress" && method === "GET") {
      await json(route, { gallery_id: 201, current_page: 0, total_pages: 21, updated_at: null });
      return;
    }

    if (path === "/api/galleries/201/lists" && method === "GET") {
      await json(route, { items: [] });
      return;
    }

    if (path === "/api/galleries/201/favorite" && method === "GET") {
      await json(route, { gid: 800201, token: "tok-800201", favorite: false, favcats: [], favcat_names: [], note: null });
      return;
    }

    if (path === "/api/lists" && method === "GET") {
      await json(route, { items: [] });
      return;
    }

    if (path === "/api/tags/search" && method === "GET") {
      await json(route, {
        total: 2,
        page: 1,
        page_size: Number(url.searchParams.get("page_size") || "100"),
        facets:
          url.searchParams.get("page_size") === "1"
            ? [
                { namespace: "artist", total: 12 },
                { namespace: "language", total: 8 },
              ]
            : [],
        items: [
          { namespace: "artist", name: "creator", display: "创作者", usage_count: 15 },
          { namespace: "language", name: "chinese", display: "中文", usage_count: 9 },
        ],
      });
      return;
    }

    await route.fallback();
  });

  return calls;
}

test.describe("series list, detail and tags series tab", () => {
  test.beforeAll(() => {
    mkdirSync(SHOTS, { recursive: true });
  });

  test("list pagination -> detail -> browser back restores page and scroll position", async ({
    page,
  }) => {
    const csp = watchCsp(page);
    await page.addInitScript(() => {
      localStorage.setItem("gv_page_size", "12");
    });
    await installSeriesUiMock(page);

    await page.goto("/#/series");
    await expect(page.getByTestId("series-view")).toBeVisible();
    await expect(page.getByTestId("series-card")).toHaveCount(12);

    await page.getByTestId("series-pager").locator('[data-pager="next"]').click();
    await expect(page).toHaveURL(/#\/series\?.*page=2/);
    await expect(page.getByTestId("series-page-info")).toContainText("2 / 2");

    await page.evaluate(() => window.scrollTo(0, 260));
    const scrollBefore = await page.evaluate(() => window.scrollY);
    expect(scrollBefore).toBeGreaterThan(0);

    const targetCard = page.getByTestId("series-card").filter({ hasText: "Crimson Harbor Omnibus" });
    await expect(targetCard).toBeVisible();
    await targetCard.getByTestId("series-card-link").click();

    await expect(page).toHaveURL(/#\/series\/2$/);
    await expect(page.getByTestId("series-detail-view")).toBeVisible();
    await expect(page.getByTestId("series-detail-header")).toContainText("Crimson Harbor Omnibus");
    await expect(page.getByTestId("series-detail-pager")).toBeVisible();

    await page.goBack();
    await expect(page).toHaveURL(/#\/series\?.*page=2/);
    await expect(page.getByTestId("series-card")).toHaveCount(12);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThanOrEqual(
      Math.max(0, scrollBefore - 20),
    );
    expect(csp).toEqual([]);
  });

  test("tags page series tab -> search -> navigate to detail without tag menu", async ({
    page,
  }) => {
    await installSeriesUiMock(page);

    await page.goto("/#/tags");
    await expect(page.getByTestId("tags-view")).toBeVisible();

    const allPill = page.getByTestId("tags-ns-all");
    const seriesPill = page.getByTestId("tags-ns-series");
    await expect(allPill).toContainText("20");
    await expect(seriesPill).toContainText("30");

    await seriesPill.click();
    await expect(page).toHaveURL(/#\/tags\?ns=series/);
    await expect(page.getByTestId("tags-series-cloud")).toBeVisible();

    const firstLink = page.getByTestId("tags-series-link").first();
    await expect(firstLink).toContainText("Crimson Harbor Omnibus");
    await expect(firstLink).toHaveAttribute("aria-label", /Crimson Harbor Omnibus.*28/);

    await firstLink.click({ button: "right" });
    await expect(page.getByTestId("tag-menu")).toHaveCount(0);

    await page.locator('[data-testid="tags-search-input"] input').fill("Crimson");
    await page.getByTestId("tags-search-submit").click();
    await expect(page).toHaveURL(/#\/tags\?.*q=Crimson.*ns=series|#\/tags\?.*ns=series.*q=Crimson/);
    await expect(page.getByTestId("tags-series-item")).toHaveCount(1);

    await page.getByTestId("tags-series-link").first().click();
    await expect(page).toHaveURL(/#\/series\/2$/);
    await expect(page.getByTestId("series-detail-header")).toContainText("Crimson Harbor Omnibus");

    await page.getByTestId("series-detail-back").click();
    await expect(page).toHaveURL(/#\/tags\?.*ns=series/);
  });

  test("detail back button returns to gallery detail when coming from gallery, or series list on direct open", async ({
    page,
  }) => {
    await installSeriesUiMock(page);

    await page.goto("/#/series/2");
    await expect(page.getByTestId("series-detail-view")).toBeVisible();
    await expect(page.getByTestId("series-detail-nav").locator("nav")).toHaveCount(0);
    await expect(page.getByTestId("series-detail-back")).toHaveText("返回系列列表");
    await page.getByTestId("series-detail-back").click();
    await expect(page).toHaveURL(/#\/series$/);

    await page.goto("/#/gallery/201");
    await expect(page.getByTestId("gallery-series-link")).toBeVisible();
    await page.getByTestId("gallery-series-link").click();
    await expect(page).toHaveURL(/#\/series\/2$/);
    await expect(page.getByTestId("series-detail-back")).toHaveText("返回");
    await page.getByTestId("series-detail-back").click();
    await expect(page).toHaveURL(/#\/gallery\/201$/);
  });

  test("detail rename, add, remove, delete and 404 fallback", async ({ page }) => {
    const calls = await installSeriesUiMock(page);

    await page.goto("/#/series/1");
    await expect(page.getByTestId("series-detail-view")).toBeVisible();
    await expect(page.getByTestId("series-detail-header")).toContainText("Synthetic Series 01");

    await page.getByTestId("series-rename").click();
    await page.locator('[data-testid="series-name-input"] input').fill("Renamed Anthology");
    await page.getByTestId("series-name-submit").click();
    await expect.poll(() => calls.renames).toEqual([{ id: 1, name: "Renamed Anthology" }]);
    await expect(page.getByTestId("series-detail-header")).toContainText("Renamed Anthology");

    await page.getByTestId("series-add-item").click();
    const addDialog = page.getByTestId("series-add-dialog");
    await expect(addDialog).toBeVisible();
    await addDialog.locator('input[type="checkbox"]').first().check({ force: true });
    await addDialog.getByTestId("series-add-submit").click();
    await expect.poll(() => calls.adds).toEqual([{ id: 1, gids: [910001] }]);

    const firstMember = page.getByTestId("series-member").first();
    await firstMember.locator('input[type="checkbox"]').check({ force: true });
    await expect(page.getByTestId("series-selection")).toContainText("1");
    await page.getByTestId("series-remove-selected").click();
    await page.getByTestId("series-remove-confirm").click();
    await expect.poll(() => calls.localRemovals.length).toBe(1);

    await page.getByTestId("series-delete").click();
    await page.getByTestId("series-delete-confirm").click();
    await expect.poll(() => calls.deletes).toEqual([1]);
    await expect(page).toHaveURL(/#\/series$/);

    await page.goto("/#/series/99999");
    await expect(page.getByTestId("series-not-found")).toBeVisible();
    await page.getByTestId("series-not-found").locator("button").click();
    await expect(page).toHaveURL(/#\/series$/);
  });

  test("same-named series carry their author on cards, tags and join options", async ({ page }) => {
    await installSeriesUiMock(page);

    await page.goto("/#/series?q=Twin");
    await expect(page.getByTestId("series-card")).toHaveCount(2);
    await expect(page.getByTestId("series-card-author")).toHaveText(["Maker 7", "Maker 3"]);
    await page.screenshot({ path: `${SHOTS}/series-same-name-cards.png` });

    await page.goto("/#/series?q=Crimson");
    await expect(page.getByTestId("series-card")).toHaveCount(1);
    await expect(page.getByTestId("series-card-author")).toHaveCount(0);

    await page.goto("/#/tags?ns=series&q=Twin");
    await expect(page.getByTestId("tags-series-link")).toHaveText([
      "Twin Lantern · Maker 3",
      "Twin Lantern · Maker 7",
    ]);
    await page.screenshot({ path: `${SHOTS}/series-same-name-tags.png` });

    await page.goto("/#/gallery/201");
    const options = page.getByTestId("gallery-series-select").locator("option");
    await expect(options.filter({ hasText: "Twin Lantern" })).toHaveText([
      "Twin Lantern · Maker 7",
      "Twin Lantern · Maker 3",
    ]);
    await expect(options.filter({ hasText: "Crimson" })).toHaveText(["Crimson Harbor Omnibus"]);
  });

  test("keyboard navigation and accessible names on series cards and tags series links", async ({
    page,
  }) => {
    await installSeriesUiMock(page);

    await page.goto("/#/series");
    const firstCardLink = page.getByTestId("series-card-link").first();
    await expect(firstCardLink).toBeVisible();
    await expect(firstCardLink).toHaveAttribute("aria-label", /.+/);
    await firstCardLink.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/series\/\d+$/);

    await page.goto("/#/tags?ns=series");
    const firstSeriesTag = page.getByTestId("tags-series-link").first();
    await expect(firstSeriesTag).toBeVisible();
    await expect(firstSeriesTag).toHaveAttribute("aria-label", /.+/);
    await firstSeriesTag.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/series\/\d+$/);
  });

  test("screenshots for series list, series detail and tags series in light/dark x desktop/mobile", async ({
    page,
  }) => {
    await installSeriesUiMock(page);

    const targets = [
      { key: "series-list", url: "/#/series", ready: "series-grid" },
      { key: "series-detail", url: "/#/series/2", ready: "series-member-grid" },
      { key: "tags-series", url: "/#/tags?ns=series", ready: "tags-series-cloud" },
    ];
    const themes: Array<"light" | "dark"> = ["light", "dark"];
    const viewports = [
      { label: "1280", width: 1280, height: 900 },
      { label: "390", width: 390, height: 844 },
    ];

    for (const theme of themes) {
      await page.emulateMedia({ colorScheme: theme });
      for (const vp of viewports) {
        await page.setViewportSize({ width: vp.width, height: vp.height });
        for (const target of targets) {
          await page.goto(target.url);
          await page.evaluate((mode) => {
            document.documentElement.dataset.theme = mode;
          }, theme);
          await expect(page.getByTestId(target.ready)).toBeVisible();
          await expectNoHorizontalOverflow(page);
          await page.screenshot({
            path: join(SHOTS, `${target.key}-${theme}-${vp.label}.png`),
            fullPage: false,
          });
        }
      }
    }
  });
});
