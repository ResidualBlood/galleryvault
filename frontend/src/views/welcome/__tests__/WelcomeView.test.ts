import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import WelcomeView from "../WelcomeView.vue";
import { getOnboardingStatus } from "@/api/auth";
import { fetchSettings, saveSettings } from "@/api/settings";
import { request } from "@/api/client";
import {
  ensureAppSettings,
  peekAppSettings,
  resetAppSettingsCache,
} from "@/composables/useAppSettings";
import { i18n } from "@/i18n";

vi.mock("@/api/auth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth")>();
  return { ...actual, getOnboardingStatus: vi.fn() };
});

vi.mock("@/api/settings", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/settings")>();
  return { ...actual, fetchSettings: vi.fn(), saveSettings: vi.fn() };
});

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, request: vi.fn() };
});

describe("WelcomeView settings cache reset and cover sanitization", () => {
  beforeEach(() => {
    resetAppSettingsCache();
    vi.mocked(getOnboardingStatus).mockResolvedValue({
      password_default: false,
      exhentai_configured: false,
      library_count: 1,
    });
    vi.mocked(fetchSettings).mockResolvedValue({
      exhentai_base_url: "https://exhentai.org",
      favorites_cloud_open: "app",
    });
    vi.mocked(saveSettings).mockResolvedValue({});
    vi.mocked(request).mockResolvedValue({
      items: [
        {
          id: 9,
          gid: 90,
          token: "t",
          title: "Unsafe Cover",
          category: "manga",
          page_count: 10,
          cover_url: "javascript:alert(1)",
          tags: [],
        },
      ],
    });
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("resets the shared app settings cache after saving site settings and blocks unsafe cover URLs", async () => {
    await ensureAppSettings();
    expect(peekAppSettings()).not.toBeNull();

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/welcome", name: "welcome", component: WelcomeView },
        { path: "/browse", name: "browse", component: { template: "<div />" } },
      ],
    });
    await router.push("/welcome");
    await router.isReady();

    const wrapper = mount(WelcomeView, {
      global: { plugins: [createPinia(), router, i18n] },
    });
    await flushPromises();

    expect(wrapper.find(".welcome__recent-image").exists()).toBe(false);

    const select = wrapper.get('[data-testid="welcome-base-url"] select');
    await select.setValue("https://e-hentai.org");
    await wrapper.get('[data-testid="welcome-save-site"]').trigger("click");
    await flushPromises();

    expect(saveSettings).toHaveBeenCalledWith({ exhentai_base_url: "https://e-hentai.org" });
    expect(peekAppSettings()).toBeNull();
    wrapper.unmount();
  });
});
