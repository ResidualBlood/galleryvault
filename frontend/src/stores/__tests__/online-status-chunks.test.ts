import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { fetchOnlineStatus } from "@/api/eh";
import { useDownloadsStore } from "@/stores/downloads";

const requestMock = vi.hoisted(() => vi.fn());

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, request: requestMock };
});

const gids = Array.from({ length: 250 }, (_, index) => index + 1);
let inLibrary = false;

beforeEach(() => {
  setActivePinia(createPinia());
  inLibrary = false;
  requestMock.mockReset();
  requestMock.mockImplementation(async (endpoint: { path: string }) => {
    const asked = new URL(endpoint.path, "http://test").searchParams.get("gids")!.split(",");
    return {
      items: asked.slice(0, 100).map((gid) => ({
        gid: Number(gid),
        in_library: inLibrary,
        download_status: null,
      })),
    };
  });
});

describe("online status for more than 100 galleries", () => {
  it("asks in groups of 100 and returns every row", async () => {
    const rows = await fetchOnlineStatus(gids);

    expect(rows.map((row) => row.gid)).toEqual(gids);
    expect(requestMock).toHaveBeenCalledTimes(3);
  });

  it("updates the cache of the last gallery and clears it after removal", async () => {
    const store = useDownloadsStore();
    for (const gid of gids) store.watch(gid);
    inLibrary = true;
    await store.refresh();
    await store.refresh();
    expect(store.entries[250].inLibrary).toBe(true);

    inLibrary = false;
    await store.refresh();
    expect(store.entries[250].inLibrary).toBe(false);
    store.stop();
  });
});
