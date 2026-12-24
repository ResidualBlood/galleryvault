import { beforeEach, describe, expect, it, vi } from "vitest";
import { DELETE_LOCK_TIMEOUT_MS, request } from "./client";
import {
  DEDUP_DELETE_TIMEOUT_MS,
  deleteDuplicateBatch,
  removeFavorites,
  resolveLibraryDuplicate,
} from "./duplicates";
import { removeFavorite } from "./favorites";
import { deleteGallery } from "./gallery";
import { deleteGalleriesBulk, deleteGalleriesFiltered } from "./library";
import { purgeGalleries } from "./recycle";

vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return {
    ...actual,
    request: vi.fn(async () => ({})),
  };
});

describe("delete-lock endpoints share DELETE_LOCK_TIMEOUT_MS (110s)", () => {
  beforeEach(() => {
    vi.mocked(request).mockClear();
  });

  it("exports 110_000ms from a single shared constant", () => {
    expect(DELETE_LOCK_TIMEOUT_MS).toBe(110_000);
    expect(DEDUP_DELETE_TIMEOUT_MS).toBe(DELETE_LOCK_TIMEOUT_MS);
  });

  it("passes DELETE_LOCK_TIMEOUT_MS on every delete-lock API call", async () => {
    await deleteDuplicateBatch([{ gid: 1, keeper_gid: 2 }], false);
    await resolveLibraryDuplicate(1, "/library/a.cbz", true);
    await removeFavorites([1], true);
    await removeFavorite([1]);
    await deleteGallery(1, true);
    await deleteGalleriesBulk([1], true);
    await deleteGalleriesFiltered({ delete_files: true });
    await purgeGalleries([1], true);

    const calls = vi.mocked(request).mock.calls;
    expect(calls).toHaveLength(8);
    for (const [endpoint, options] of calls) {
      expect(options?.timeoutMs, `${endpoint.method} ${endpoint.path}`).toBe(
        DELETE_LOCK_TIMEOUT_MS,
      );
    }
  });
});
