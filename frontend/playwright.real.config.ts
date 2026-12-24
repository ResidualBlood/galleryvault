import { defineConfig, devices } from "@playwright/test";
import { REAL_STORAGE_STATE } from "./e2e/real/storage";

export default defineConfig({
  testDir: "./e2e/real",
  globalSetup: "./e2e/real/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    baseURL: process.env.GV_E2E_BASE || "http://127.0.0.1:8200",
    storageState: REAL_STORAGE_STATE,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    viewport: { width: 1280, height: 900 },
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
