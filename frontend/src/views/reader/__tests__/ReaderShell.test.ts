import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import ReaderShell from "../ReaderShell.vue";
import { getReaderGallery, readerPagePath, saveReaderProgress } from "@/api/reader";
import type { PageRef, PageSource } from "@/reader/source";
import { i18n } from "@/i18n";

vi.mock("@/api/reader", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/reader")>();
  return {
    ...actual,
    getReaderGallery: vi.fn(),
    saveReaderProgress: vi.fn(),
  };
});

describe("ReaderShell progress, online safety, and retry", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(getReaderGallery).mockReset();
    vi.mocked(saveReaderProgress).mockReset();
    i18n.global.locale.value = "zh";
  });

  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("delivers the final page progress on unmount even while an earlier send is in flight", async () => {
    let releaseFirst: () => void = () => {};
    const sent: Array<{ current_page: number; total_pages: number }> = [];
    const progressSender = vi.fn((payload: { current_page: number; total_pages: number }) => {
      sent.push(payload);
      if (sent.length === 1) {
        return new Promise<void>((resolve) => {
          releaseFirst = resolve;
        });
      }
      return Promise.resolve();
    });

    const source: PageSource = {
      kind: "local",
      pageCount: 10,
      page: async (index: number): Promise<PageRef> => ({
        index,
        url: readerPagePath(7, index),
      }),
      officialUrl: () => null,
    };

    const wrapper = mount(ReaderShell, {
      props: {
        galleryId: 7,
        pageCount: 10,
        initialPage: 0,
        source,
        progressSender,
      },
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    expect(sent).toEqual([{ current_page: 0, total_pages: 10 }]);

    (wrapper.vm as unknown as { goToPage: (p: number) => void }).goToPage(4);
    wrapper.unmount();

    releaseFirst();
    await flushPromises();

    expect(sent).toContainEqual({ current_page: 4, total_pages: 10 });
  });

  it("flushes pending debounced progress before reloading another gallery", async () => {
    vi.useFakeTimers();
    try {
      const sent: Array<{ current_page: number; total_pages: number }> = [];
      const progressSender = vi.fn((payload: { current_page: number; total_pages: number }) => {
        sent.push(payload);
        return Promise.resolve();
      });

      const source: PageSource = {
        kind: "local",
        pageCount: 10,
        page: async (index: number): Promise<PageRef> => ({
          index,
          url: readerPagePath(7, index),
        }),
        officialUrl: () => null,
      };

      const wrapper = mount(ReaderShell, {
        props: {
          galleryId: 7,
          pageCount: 10,
          initialPage: 0,
          source,
          progressSender,
        },
        global: { plugins: [createPinia(), i18n] },
      });
      await flushPromises();

      (wrapper.vm as unknown as { goToPage: (p: number) => void }).goToPage(3);
      await wrapper.setProps({ galleryId: 8 });
      await flushPromises();

      expect(sent).toContainEqual({ current_page: 3, total_pages: 10 });
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("refuses to fall back to local saveReaderProgress for an online source without progressSender", async () => {
    const source: PageSource = {
      kind: "online-direct",
      pageCount: 5,
      page: async (index: number): Promise<PageRef> => ({
        index,
        url: `https://node0.hath.network/${index}.jpg`,
      }),
      officialUrl: () => "https://exhentai.org/g/123/abc/",
    };

    const wrapper = mount(ReaderShell, {
      props: {
        galleryId: 123,
        pageCount: 5,
        initialPage: 0,
        source,
      },
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    expect(saveReaderProgress).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("re-resolves the page URL on retryPage in online mode instead of reusing the stale URL", async () => {
    let attempt = 0;
    const invalidate = vi.fn();
    const pageFn = vi.fn(async (index: number): Promise<PageRef> => {
      attempt += 1;
      return {
        index,
        url: `https://node${attempt}.hath.network/${index}.jpg`,
      };
    });
    const source: PageSource & { invalidate?: (index: number) => void } = {
      kind: "online-direct",
      pageCount: 3,
      page: pageFn,
      officialUrl: () => "https://exhentai.org/g/123/abc/",
      invalidate,
    };

    const wrapper = mount(ReaderShell, {
      props: {
        galleryId: 123,
        pageCount: 3,
        initialPage: 0,
        source,
        progressSender: vi.fn().mockResolvedValue(undefined),
      },
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();

    const firstImg = wrapper.get('[data-testid="reader-page"][data-page="0"] img');
    expect(firstImg.attributes("src")).toBe("https://node1.hath.network/0.jpg");

    await firstImg.trigger("error");
    await flushPromises();

    const retryBtn = wrapper.get('[data-testid="reader-retry"]');
    await retryBtn.trigger("click");
    await flushPromises();

    expect(invalidate).toHaveBeenCalledWith(0);
    expect(wrapper.get('[data-testid="reader-page"][data-page="0"] img').attributes("src")).not.toBe(
      "https://node1.hath.network/0.jpg",
    );
    expect(wrapper.get('[data-testid="reader-page"][data-page="0"] img').attributes("src")).toContain(
      "https://node",
    );
    expect(wrapper.get('[data-testid="reader-page"][data-page="0"] img').attributes("src")).not.toContain("?r=");
    wrapper.unmount();
  });

  it("flushes debounced and in-flight progress to the old gallery id when switching galleries", async () => {
    vi.useFakeTimers();
    try {
      let releaseFirst: () => void = () => {};
      const calls: Array<{ id: number | string; current_page: number; total_pages: number }> = [];
      vi.mocked(saveReaderProgress).mockImplementation((id, payload) => {
        calls.push({ id, ...payload });
        if (calls.length === 1) {
          return new Promise<void>((resolve) => {
            releaseFirst = resolve;
          });
        }
        return Promise.resolve();
      });

      const wrapper = mount(ReaderShell, {
        props: {
          galleryId: 7,
          pageCount: 200,
          initialPage: 0,
        },
        global: { plugins: [createPinia(), i18n] },
      });
      await flushPromises();
      expect(calls).toEqual([{ id: 7, current_page: 0, total_pages: 200 }]);

      (wrapper.vm as unknown as { goToPage: (p: number) => void }).goToPage(199);
      await wrapper.setProps({ galleryId: 8, pageCount: 300, initialPage: 0 });
      await flushPromises();

      releaseFirst();
      await flushPromises();

      expect(calls).toContainEqual({ id: 7, current_page: 199, total_pages: 200 });
      expect(calls).not.toContainEqual({ id: 8, current_page: 199, total_pages: 200 });
      expect(calls).toContainEqual({ id: 8, current_page: 0, total_pages: 300 });
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("sends the latest page immediately on pagehide even while an earlier progress request is in flight", async () => {
    const calls: Array<{ id: number | string; current_page: number; total_pages: number }> = [];
    vi.mocked(saveReaderProgress).mockImplementation((id, payload) => {
      calls.push({ id, ...payload });
      if (calls.length === 1) {
        return new Promise<void>(() => {});
      }
      return Promise.resolve();
    });

    const wrapper = mount(ReaderShell, {
      props: {
        galleryId: 7,
        pageCount: 200,
        initialPage: 0,
      },
      global: { plugins: [createPinia(), i18n] },
    });
    await flushPromises();
    expect(calls).toEqual([{ id: 7, current_page: 0, total_pages: 200 }]);

    (wrapper.vm as unknown as { goToPage: (p: number) => void }).goToPage(199);
    window.dispatchEvent(new Event("pagehide"));
    await flushPromises();

    expect(calls).toContainEqual({ id: 7, current_page: 199, total_pages: 200 });
    wrapper.unmount();
  });
});
