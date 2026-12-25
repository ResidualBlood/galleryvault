import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");

function parseArgs(argv) {
  const args = {
    baseUrl: process.env.GV_SHOT_BASE_URL || "http://127.0.0.1:18200",
    password: process.env.GV_SHOT_PASSWORD || "p1a2s3s4",
    outDir: process.env.GV_SHOT_OUT_DIR || path.join(REPO_ROOT, "docs/screenshots"),
    only: null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const next = argv[i + 1];
    if (key === "--base-url" && next) {
      args.baseUrl = next.replace(/\/+$/, "");
      i += 1;
    } else if (key === "--password" && next) {
      args.password = next;
      i += 1;
    } else if (key === "--out-dir" && next) {
      args.outDir = path.resolve(next);
      i += 1;
    } else if (key === "--only" && next) {
      args.only = new Set(
        next
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean),
      );
      i += 1;
    }
  }
  return args;
}

async function waitPageSettled(page) {
  await page.waitForLoadState("networkidle").catch(() => {});
  await page.waitForTimeout(450);
  await page.evaluate(async () => {
    const doc = globalThis.document;
    const imgs = Array.from(doc.querySelectorAll("img"));
    await Promise.all(
      imgs.map((img) => {
        if (img.complete && img.naturalWidth > 0) return Promise.resolve();
        return new Promise((resolve) => {
          const timer = setTimeout(resolve, 4000);
          img.addEventListener("load", () => { clearTimeout(timer); resolve(); }, { once: true });
          img.addEventListener("error", () => { clearTimeout(timer); resolve(); }, { once: true });
        });
      }),
    );
    if (doc.fonts && doc.fonts.ready) {
      await doc.fonts.ready;
    }
  });
  await page.waitForTimeout(250);
}

function buildOnlineItems(galleries, lang) {
  const sample = galleries.slice(0, 8);
  return sample.map((g, idx) => ({
    gid: Number(g.gid || 9000001 + idx),
    token: String(g.token || `a1b2c3d40${idx}`),
    title: String((lang === "zh" ? g.title_jpn || g.title : g.title) || `Synthetic Work ${idx + 1}`),
    url: `https://e-hentai.org/g/${g.gid || 9000001 + idx}/${g.token || "a1b2c3d401"}/`,
    thumb: `/api/galleries/${g.id}/thumb/0`,
    category: String(g.category || "Doujinshi"),
    pages: Number(g.page_count || 8),
    rating: Number(g.rating || 4.7),
    tags: Array.isArray(g.tags) ? g.tags.slice(0, 6) : [],
    posted: "2026-12-22 14:30",
    posted_text: `2026-12-${String(24 - idx).padStart(2, "0")} 14:${String(10 + idx * 5).padStart(2, "0")}`,
    uploader: String(g.uploader || "archivist_a"),
    in_library: idx < 4,
    gallery_id: idx < 4 ? g.id : null,
    favorited: idx % 2 === 0,
    favcat: idx % 2 === 0 ? idx % 4 : null,
    download_status: null,
  }));
}

async function run() {
  const { baseUrl, password, outDir, only } = parseArgs(process.argv.slice(2));
  fs.mkdirSync(outDir, { recursive: true });

  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
      colorScheme: "dark",
    });

    let onlineItems = [];
    let fallbackThumbBytes = null;

    await context.route("**/api/favorites/cover**", (route) => {
      if (fallbackThumbBytes) {
        return route.fulfill({
          status: 200,
          contentType: "image/jpeg",
          body: fallbackThumbBytes,
        });
      }
      return route.continue();
    });

    await context.route("**/api/settings/cookie-health**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          configured: true,
          status: "ok",
          healthy: true,
          checked_at: "2026-12-25T05:00:00Z",
          message: "",
        }),
      }),
    );

    await context.route("**/api/quota**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          gp: 125000,
          credits: 48000,
          image_limit_used: 120,
          image_limit_total: 5000,
          image_limit_reset_cost: 0,
          cached_at: "2026-12-25T05:00:00Z",
          stale: false,
        }),
      }),
    );

    await context.route("**/api/eh/search**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          state: "ok",
          items: onlineItems,
          next: "9000008",
          prev: null,
          list: "search",
        }),
      }),
    );

    await context.route("**/api/eh/status**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          items: onlineItems.map((it) => ({
            gid: it.gid,
            in_library: it.in_library,
            gallery_id: it.gallery_id,
            favorited: it.favorited,
            favcat: it.favcat,
            download_status: null,
          })),
        }),
      }),
    );

    const page = await context.newPage();
    await page.addInitScript(() => {
      globalThis.localStorage.setItem("gv_theme", "dark");
    });

    await page.goto(`${baseUrl}/#/login`, { waitUntil: "networkidle" });
    const passwordInput = page.locator("#login-password");
    if (await passwordInput.isVisible().catch(() => false)) {
      await passwordInput.fill(password);
      await page.locator('[data-testid="login-submit"]').click();
      await page.waitForURL((u) => !u.hash.startsWith("#/login"), { timeout: 15000 });
    }
    await waitPageSettled(page);

    const galleriesResp = await page.evaluate(async () => {
      const res = await fetch("/api/galleries?page=1&page_size=24&tags_limit=0", { credentials: "include" });
      return res.json();
    });
    const galleries = Array.isArray(galleriesResp?.items) ? galleriesResp.items : [];
    if (!galleries.length) {
      throw new Error(
        "No galleries found; run scripts/seed_screenshot_data.py --library <dir> --downloads <dir> --archive <dir> --confirm-seed-overwrite first.",
      );
    }
    onlineItems = buildOnlineItems(galleries, "zh");

    const seriesResp = await page.evaluate(async () => {
      const res = await fetch("/api/series?page=1&page_size=25&category=all&sort=count", { credentials: "include" });
      return res.json();
    });
    const seriesList = Array.isArray(seriesResp?.items) ? seriesResp.items : [];
    const targetSeries = seriesList[0];
    if (!targetSeries) {
      throw new Error(
        "No series found; run scripts/seed_screenshot_data.py --library <dir> --downloads <dir> --archive <dir> --confirm-seed-overwrite first.",
      );
    }

    const readerGallery = galleries.find((g) => Number(g.gid) === 9000001) || galleries[0];
    const cloudCoverGallery = galleries.find((g) => Number(g.gid) === 9000014) || galleries[0];
    const thumbResp = await context.request.get(`${baseUrl}/api/galleries/${cloudCoverGallery.id}/thumb/0`);
    if (thumbResp.ok()) {
      fallbackThumbBytes = await thumbResp.body();
    }

    const targets = [
      { name: "browse", hash: "#/browse" },
      { name: "online", hash: "#/online" },
      { name: "library", hash: "#/library" },
      { name: "series", hash: "#/series" },
      { name: "series_detail", hash: `#/series/${targetSeries.id}` },
      { name: "tags", hash: "#/tags" },
      { name: "history", hash: "#/history" },
      { name: "favorites", hash: "#/favorites" },
      { name: "downloads", hash: "#/downloads" },
      { name: "updates", hash: "#/updates" },
      { name: "duplicates", hash: "#/duplicates" },
      { name: "recycle", hash: "#/recycle" },
      { name: "integrity", hash: "#/integrity" },
      { name: "archive", hash: "#/archive" },
      { name: "reader", hash: `#/reader/${readerGallery.id}/1` },
      { name: "logs", hash: "#/logs" },
      { name: "settings", hash: "#/settings" },
    ];

    for (const lang of ["zh", "en"]) {
      const titleDisplay = lang === "zh" ? "japanese" : "english";
      await page.evaluate(async ({ langValue, titleMode }) => {
        globalThis.localStorage.setItem("gv_lang", langValue);
        globalThis.localStorage.setItem("gv_theme", "dark");
        const csrf = globalThis.document.cookie
          .split(";")
          .map((c) => c.trim())
          .find((c) => c.startsWith("galleryvault_csrf="))
          ?.split("=")[1] || "";
        await fetch("/api/settings", {
          method: "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": decodeURIComponent(csrf),
          },
          body: JSON.stringify({ title_display: titleMode }),
        });
      }, { langValue: lang, titleMode: titleDisplay });

      const langGalleriesResp = await page.evaluate(async () => {
        const res = await fetch("/api/galleries?page=1&page_size=24&tags_limit=0", { credentials: "include" });
        return res.json();
      });
      onlineItems = buildOnlineItems(
        Array.isArray(langGalleriesResp?.items) ? langGalleriesResp.items : galleries,
        lang,
      );

      await page.goto(`${baseUrl}/#/browse`, { waitUntil: "networkidle" });
      await page.reload({ waitUntil: "networkidle" });
      await waitPageSettled(page);

      for (const target of targets) {
        if (only && !only.has(target.name)) continue;
        await page.goto(`${baseUrl}/${target.hash}`, { waitUntil: "networkidle" });
        await waitPageSettled(page);
        if (target.name === "reader") {
          await page.mouse.click(720, 450);
          await page.waitForSelector('[data-testid="reader-shell"][data-bars="visible"]', {
            timeout: 5000,
          });
          await page.waitForTimeout(250);
        }
        const outPath = path.join(outDir, `${target.name}_${lang}.png`);
        await page.screenshot({ path: outPath, fullPage: false });
        console.log(`captured ${path.relative(REPO_ROOT, outPath)}`);
      }
    }
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
