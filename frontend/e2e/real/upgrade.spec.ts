import { mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { chromium, expect, test, type BrowserContext, type Locator, type Page } from "@playwright/test";

const PROFILE = process.env.GV_E2E_PROFILE;
const BASE = process.env.GV_E2E_BASE || "http://127.0.0.1:8200";
const PASSWORD = process.env.GV_E2E_PASSWORD;
const LEGACY_CACHE = /^gv-shell-/;
const PRECACHE = /^gv-precache-/;

test.describe("service worker upgrade @upgrade", () => {
  test.skip(!PROFILE, "GV_E2E_PROFILE not set");
  test.skip(!PASSWORD, "GV_E2E_PASSWORD not set");

  let context: BrowserContext;

  test.afterEach(async () => {
    await context?.close().catch(() => undefined);
  });

  async function openProfile(): Promise<Page> {
    mkdirSync(dirname(PROFILE as string), { recursive: true });
    context = await chromium.launchPersistentContext(PROFILE as string, {
      headless: true,
      baseURL: BASE,
      viewport: { width: 1280, height: 900 },
    });
    const page = context.pages()[0] ?? (await context.newPage());
    await page.goto("/");

    const loginCard = page.getByTestId("login-card");
    const legacyLogin = page.locator('form[data-action="login"]');
    const newShell = page.getByTestId("content");
    const legacyShell = page.locator("#topbar");

    async function anyVisible(locator: Locator): Promise<boolean> {
      const count = await locator.count();
      for (let index = 0; index < count; index += 1) {
        if (await locator.nth(index).isVisible().catch(() => false)) return true;
      }
      return false;
    }

    const ready = async (): Promise<boolean> =>
      (await anyVisible(loginCard)) ||
      (await anyVisible(legacyLogin)) ||
      (await anyVisible(newShell)) ||
      (await anyVisible(legacyShell));
    await expect.poll(ready, { timeout: 30_000 }).toBe(true);

    if (await anyVisible(loginCard)) {
      await page.getByLabel(/密码|Password/).fill(PASSWORD as string);
      await page.getByTestId("login-submit").click();
    } else if (await anyVisible(legacyLogin)) {
      const form = legacyLogin.first();
      await form.locator('input[name="password"]').fill(PASSWORD as string);
      await form.locator('button[type="submit"]').click();
    }
    await expect
      .poll(async () => (await anyVisible(newShell)) || (await anyVisible(legacyShell)), {
        timeout: 30_000,
      })
      .toBe(true);
    return page;
  }

  async function cacheKeys(page: Page): Promise<string[]> {
    return page.evaluate(() => caches.keys()).catch(() => []);
  }

  async function waitForCaches(
    page: Page,
    predicate: (keys: string[]) => boolean,
    timeout = 45_000,
  ): Promise<string[]> {
    const deadline = Date.now() + timeout;
    let keys: string[] = [];
    while (Date.now() < deadline) {
      keys = await cacheKeys(page);
      if (predicate(keys)) return keys;
      await page.waitForTimeout(500);
    }
    throw new Error(`cache condition not met; caches: ${keys.join(", ") || "(none)"}`);
  }

  test("@upgrade-a legacy worker is active on the legacy build", async () => {
    const page = await openProfile();
    await page.waitForFunction(
      () => navigator.serviceWorker.getRegistration().then((reg) => Boolean(reg?.active)),
      null,
      { timeout: 30_000 },
    );

    const keys = await waitForCaches(page, (list) => list.some((key) => LEGACY_CACHE.test(key)));
    expect(keys.some((key) => LEGACY_CACHE.test(key))).toBe(true);

    const state = await page.evaluate(async () => {
      const reg = await navigator.serviceWorker.getRegistration();
      return { active: reg?.active?.scriptURL ?? "", controlled: Boolean(navigator.serviceWorker.controller) };
    });
    expect(state.active).toContain("/sw.js");
    expect(state.controlled).toBe(true);
  });

  test("@upgrade-b new worker replaces the legacy one on the first start", async () => {
    const page = await openProfile();
    await page.waitForFunction(
      () => navigator.serviceWorker.getRegistration().then((reg) => Boolean(reg?.active)),
      null,
      { timeout: 30_000 },
    );

    await expect(page.getByTestId("content")).toBeVisible({ timeout: 45_000 });
    await expect(page.getByTestId("pwa-update")).toBeHidden();

    const keys = await waitForCaches(
      page,
      (list) => list.some((key) => PRECACHE.test(key)) && !list.some((key) => LEGACY_CACHE.test(key)),
    );
    expect(keys.some((key) => PRECACHE.test(key))).toBe(true);
    expect(keys.some((key) => LEGACY_CACHE.test(key))).toBe(false);

    const state = await page.evaluate(async () => {
      const reg = await navigator.serviceWorker.getRegistration();
      return { active: reg?.active?.scriptURL ?? "", controlled: Boolean(navigator.serviceWorker.controller) };
    });
    expect(state.active).toContain("/sw.js");
    expect(state.controlled).toBe(true);
  });

  test("@upgrade-c legacy worker wins again when the old build is restored", async () => {
    const page = await openProfile();
    await page.waitForFunction(
      () => navigator.serviceWorker.getRegistration().then((reg) => Boolean(reg?.active)),
      null,
      { timeout: 30_000 },
    );

    const keys = await waitForCaches(
      page,
      (list) => list.some((key) => LEGACY_CACHE.test(key)) && !list.some((key) => PRECACHE.test(key)),
    );
    expect(keys.some((key) => LEGACY_CACHE.test(key))).toBe(true);
    expect(keys.some((key) => PRECACHE.test(key))).toBe(false);

    const state = await page.evaluate(async () => {
      const reg = await navigator.serviceWorker.getRegistration();
      return { active: reg?.active?.scriptURL ?? "", controlled: Boolean(navigator.serviceWorker.controller) };
    });
    expect(state.active).toContain("/sw.js");
    expect(state.controlled).toBe(true);
  });
});
