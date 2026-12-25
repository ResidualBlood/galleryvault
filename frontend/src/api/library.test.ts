import { afterEach, describe, expect, it, vi } from "vitest";
import { addGalleriesToFavorites } from "./library";

describe("addGalleriesToFavorites throttling", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("pauses 200ms between chunks of 25 items just like addFavoritesBatch", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockImplementation(async (_url: string, init?: RequestInit) => {
      const parsed = JSON.parse(String(init?.body ?? "{}")) as {
        items?: Array<{ gid: number }>;
      };
      const gids = (parsed.items ?? []).map((item) => item.gid);
      return new Response(
        JSON.stringify({
          cloud_ok: true,
          cloud_failed: [],
          successful_gids: gids,
          local_added: gids.length,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const items = Array.from({ length: 26 }, (_, i) => ({
      gid: 1000 + i,
      token: `tok${i}`,
    }));

    const task = addGalleriesToFavorites(items, 0);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(199);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    const result = await task;
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result.successful_gids).toHaveLength(26);
    expect(result.cloud_ok).toBe(true);
  });
});
