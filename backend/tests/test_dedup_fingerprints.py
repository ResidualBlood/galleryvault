"""Gallery fingerprints (docs/specs/dedup-series.md §5.2) against real files and PostgreSQL.

Every test runs in a throwaway database and skips when none is reachable; the
container acceptance requires 0 skipped.
"""

import asyncio
import io
import logging
import os
import threading
import time
import uuid
import zipfile
import zlib
from datetime import timedelta
from pathlib import Path

import py7zr
import pytest
from gallery_dedup import make_item, page_key, page_sizes, relate, sampled_pages, title_tokens
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_series_plan import throwaway_database

from galleryvault.app.schemas import SettingsRequest
from galleryvault.config import EDITABLE_SETTINGS, Settings
from galleryvault.db.models import (
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    GalleryPage,
    GalleryTag,
    Tag,
)
from galleryvault.services.dedup import fingerprints as fp

# -- made-up files -----------------------------------------------------------


def pattern(seed: int) -> int:
    """A usable 256-bit hash that differs widely between seeds."""
    value = 0
    state = seed * 2654435761 + 1
    for _ in range(256):
        state = (state * 6364136223846793005 + 1442695040888963407) % (1 << 64)
        value = (value << 1) | (state >> 63)
    return value


def thumbnail(bits: int) -> bytes:
    """A 17x16 grey image whose row gradients spell ``bits`` (lossless, identity resize)."""
    pixels = bytearray()
    for row in range(16):
        level = 128
        pixels.append(level)
        for col in range(16):
            bit = (bits >> (255 - (row * 16 + col))) & 1
            level += -7 if bit else 7
            pixels.append(level)
    out = io.BytesIO()
    Image.frombytes("L", (17, 16), bytes(pixels)).save(out, format="PNG")
    return out.getvalue()


def page_bytes(label: str) -> bytes:
    return (label * 8).encode()


class Library:
    """Galleries on disk, their rows and their cached thumbnails."""

    def __init__(self, factory, root: Path) -> None:
        self.factory = factory
        self.root = root
        self.thumbs = root / "thumbs"

    async def add(
        self,
        gid: int,
        pages: list[str],
        *,
        title: str | None = None,
        storage_type: str = "cbz",
        artists: tuple[str, ...] = (),
        thumbs: bool = True,
    ) -> int:
        path = self.root / (f"{gid}.cbz" if storage_type == "cbz" else f"{gid}")
        names = self._write(path, pages, storage_type)
        async with self.factory() as session, session.begin():
            row = Gallery(
                gid=gid,
                title=title or f"Made Up Gallery Number {gid}",
                storage_type=storage_type,
                storage_path=str(path),
                path_hash=uuid.uuid4().hex,
                storage_signature=f"sig-{uuid.uuid4().hex}",
                storage_mtime_ns=path.stat().st_mtime_ns,
                page_count=len(pages),
                expunged=False,
                trashed=False,
            )
            session.add(row)
            await session.flush()
            session.add_all(self._rows(row.id, path, names, pages, storage_type))
            for name in artists:
                tag = await session.scalar(
                    select(Tag).where(Tag.namespace == "artist", Tag.name == name)
                )
                if tag is None:
                    tag = Tag(namespace="artist", name=name)
                    session.add(tag)
                    await session.flush()
                session.add(GalleryTag(gallery_id=row.id, tag_id=tag.id))
            gallery_id = row.id
        if thumbs:
            for index, label in enumerate(pages):
                self.thumb(gallery_id, index, label)
        return gallery_id

    def _write(self, path: Path, pages: list[str], storage_type: str) -> list[str]:
        names = [f"{index:03d}.jpg" for index in range(len(pages))]
        if storage_type == "cbz":
            with zipfile.ZipFile(path, "w") as archive:
                for name, label in zip(names, pages, strict=True):
                    archive.writestr(name, page_bytes(label))
        else:
            path.mkdir(exist_ok=True)
            for name, label in zip(names, pages, strict=True):
                (path / name).write_bytes(page_bytes(label))
        return names

    def _rows(self, gallery_id, path, names, pages, storage_type):
        for index, (name, label) in enumerate(zip(names, pages, strict=True)):
            mtime = None if storage_type == "cbz" else (path / name).stat().st_mtime_ns
            yield GalleryPage(
                gallery_id=gallery_id,
                page_index=index,
                member_name=name,
                media_type="jpg",
                manifest={"size": len(page_bytes(label)), "mtime_ns": mtime},
            )

    def thumb_path(self, gallery_id: int, index: int) -> Path:
        return self.thumbs / str(gallery_id) / f"{index}.jpg"

    def thumb(self, gallery_id: int, index: int, label: str | int) -> None:
        bits = label if isinstance(label, int) else pattern(zlib.crc32(label.encode()))
        path = self.thumb_path(gallery_id, index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(thumbnail(bits))

    async def replace(self, gallery_id: int, pages: list[str]) -> None:
        """Put other bytes at the gallery's path, as a rescan would record them."""
        async with self.factory() as session, session.begin():
            row = await session.get(Gallery, gallery_id)
            path = Path(row.storage_path)
            names = self._write(path, pages, row.storage_type)
            # Coarse file times: stay clearly after the thumbnails already written.
            later = time.time_ns() + 2_000_000_000
            os.utime(path, ns=(later, later))
            row.storage_signature = f"sig-{uuid.uuid4().hex}"
            row.storage_mtime_ns = later
            row.page_count = len(pages)
            for old in await session.scalars(
                select(GalleryPage).where(GalleryPage.gallery_id == gallery_id)
            ):
                await session.delete(old)
            await session.flush()
            session.add_all(self._rows(gallery_id, path, names, pages, row.storage_type))

    async def refresh(self, **kwargs) -> int:
        # Let the coarse filesystem clock move past files the test just wrote.
        await asyncio.sleep(0.02)
        return await fp.refresh_fingerprints(self.factory, thumbs_root=self.thumbs, **kwargs)

    async def fill(self, limit: int = 20) -> int:
        await asyncio.sleep(0.02)
        return await fp.fill_folder_checksums(self.factory, thumbs_root=self.thumbs, limit=limit)

    async def row(self, gallery_id: int) -> GalleryFingerprint | None:
        async with self.factory() as session:
            row = await session.get(GalleryFingerprint, gallery_id)
        # gallery-dedup reads any other length as evidence missing.
        assert row is None or len(row.page_keys) == row.page_count
        # A look that was not taken is zero, so the count is the non-zero slots.
        assert row is None or row.looks_count == sum(1 for bits in looks_of(row) if bits)
        return row

    async def drop_pages(self, gallery_id: int, positions: set[int]) -> None:
        """Delete pages of a folder and record it as a scan would; the rest keep their files."""
        async with self.factory() as session, session.begin():
            row = await session.get(Gallery, gallery_id)
            folder = Path(row.storage_path)
            row.storage_signature = f"sig-{uuid.uuid4().hex}"
            records = await session.scalars(
                select(GalleryPage)
                .where(GalleryPage.gallery_id == gallery_id)
                .order_by(GalleryPage.page_index)
            )
            kept = []
            for index, record in enumerate(records):
                if index in positions:
                    (folder / record.member_name).unlink()
                    await session.delete(record)
                else:
                    kept.append(record)
            await session.flush()
            for index, record in enumerate(kept):
                record.page_index = index
                await session.flush()
            row.page_count = len(kept)
        # Coarse file times: stay clearly after the thumbnails already written.
        later = time.time_ns() + 2_000_000_000
        os.utime(folder, ns=(later, later))

    async def relation(self, first: int, second: int, title: str = ""):
        """What the package concludes from the two stored fingerprints."""
        items = []
        for gallery_id in (first, second):
            row = await self.row(gallery_id)
            items.append(make_item(gid=gallery_id, title=title, **fp.item_evidence(row)))
        return relate(*items)

    async def rescan_folder(self, gallery_id: int, pages: list[str], touched: set[int]) -> None:
        """Rewrite the ``touched`` pages of a folder and record it as a scan would."""
        later = time.time_ns() + 2_000_000_000
        async with self.factory() as session, session.begin():
            row = await session.get(Gallery, gallery_id)
            folder = Path(row.storage_path)
            row.storage_signature = f"sig-{uuid.uuid4().hex}"
            records = await session.scalars(
                select(GalleryPage)
                .where(GalleryPage.gallery_id == gallery_id)
                .order_by(GalleryPage.page_index)
            )
            for index, record in enumerate(records):
                if index not in touched:
                    continue
                path = folder / record.member_name
                path.write_bytes(page_bytes(pages[index]))
                os.utime(path, ns=(later, later))
                record.manifest = {"size": len(page_bytes(pages[index])), "mtime_ns": later}

    async def rows(self) -> dict[int, GalleryFingerprint]:
        async with self.factory() as session:
            found = await session.scalars(select(GalleryFingerprint))
            return {row.gallery_id: row for row in found}

    async def change(self, gallery_id: int, **values) -> None:
        async with self.factory() as session, session.begin():
            row = await session.get(Gallery, gallery_id)
            for key, value in values.items():
                setattr(row, key, value)

    async def age(self, gallery_id: int, delta: timedelta) -> None:
        async with self.factory() as session, session.begin():
            await session.execute(
                update(GalleryFingerprint)
                .where(GalleryFingerprint.gallery_id == gallery_id)
                .values(updated_at=GalleryFingerprint.updated_at - delta)
            )


@pytest.fixture
async def library(tmp_path):
    async with throwaway_database() as (_, factory):
        yield Library(factory, tmp_path)


@pytest.fixture(autouse=True)
def lanes_without_host_metrics(monkeypatch):
    monkeypatch.setattr(fp, "_disk_lanes", {})
    monkeypatch.setattr(fp, "device_stat", lambda path: None)
    monkeypatch.setattr(fp, "LookMeter", lambda disk: disk)
    fp._look_lane.cache_clear()
    yield
    fp._look_lane.cache_clear()


def looks_of(row: GalleryFingerprint) -> list[int]:
    return [int.from_bytes(row.looks[i : i + 32], "big") for i in range(0, len(row.looks), 32)]


def seeded(label: str) -> int:
    return pattern(zlib.crc32(label.encode()))


def sizes_of(*labels: str) -> list[int]:
    return [len(page_bytes(x)) for x in labels]


def keys_of(*labels: str) -> list[int]:
    return [page_key(zlib.crc32(page_bytes(x)), len(page_bytes(x))) for x in labels]


EVIDENCE = (
    "algo",
    "source_sig",
    "meta_sig",
    "page_count",
    "page_keys",
    "keys_exact",
    "size_pairs",
    "looks",
    "looks_count",
    "band_keys",
    "title_keys",
    "author_keys",
    "author_skipped",
    "error",
)


def evidence(row: GalleryFingerprint) -> dict:
    return {name: getattr(row, name) for name in EVIDENCE}


PAGES = [f"page-{n}" for n in range(20)]


# -- one gallery -------------------------------------------------------------


async def test_archive_evidence_comes_from_the_listing_and_the_thumbnails(library) -> None:
    title = "[Made Circle (Some Author)] A Long Enough Made Up Title"
    gallery = await library.add(501, PAGES, title=title, artists=("Tagged One",))

    assert await library.refresh() == 1

    row = await library.row(gallery)
    assert row.keys_exact is True
    assert row.page_keys == keys_of(*PAGES)
    assert row.page_count == len(PAGES)
    assert looks_of(row) == [seeded(label) for label in PAGES]
    assert row.looks_count == len(PAGES)
    assert row.size_pairs and row.band_keys
    assert row.title_keys == list(title_tokens(title, None, 501).stored)
    assert row.author_keys == ["some author", "tagged one"]
    assert row.author_skipped == []
    assert row.error is None
    assert (row.revision, row.links_revision) == (1, None)


async def test_band_keys_cover_the_sampled_pages_only(library) -> None:
    gallery = await library.add(502, PAGES, thumbs=False)
    outside = next(i for i in range(len(PAGES)) if i not in sampled_pages(len(PAGES)))
    library.thumb(gallery, outside, "elsewhere")

    await library.refresh()

    row = await library.row(gallery)
    assert row.looks_count == 1
    assert row.band_keys == []


async def test_an_unchanged_library_is_not_rewritten(library) -> None:
    gallery = await library.add(503, PAGES)
    await library.refresh()
    before = await library.row(gallery)

    assert await library.refresh() == 0

    after = await library.row(gallery)
    assert (after.revision, after.updated_at) == (before.revision, before.updated_at)


async def test_a_missing_thumbnail_leaves_zeros_and_is_picked_up_later(library) -> None:
    gallery = await library.add(504, PAGES[:4], thumbs=False)
    library.thumb(gallery, 0, PAGES[0])
    await library.refresh()
    assert (await library.row(gallery)).looks_count == 1
    assert await library.refresh() == 0

    library.thumb(gallery, 2, PAGES[2])

    assert await library.refresh() == 1
    row = await library.row(gallery)
    assert looks_of(row) == [seeded(PAGES[0]), 0, seeded(PAGES[2]), 0]
    assert (row.looks_count, row.revision) == (2, 2)


async def test_markers_empty_files_and_plain_pages_do_not_recompute_forever(library) -> None:
    gallery = await library.add(505, PAGES[:4], thumbs=False)
    library.thumb(gallery, 0, 0)  # a plain page: hash 0, but seen
    library.thumb_path(gallery, 1).with_suffix(".failed").write_bytes(b"x")
    library.thumb_path(gallery, 2).write_bytes(b"")
    library.thumb_path(gallery, 3).write_bytes(b"not an image")

    assert await library.refresh() == 1
    row = await library.row(gallery)
    assert looks_of(row) == [1, 0, 0, 0]  # seen and plain is not the same as not seen

    assert await library.refresh() == 0
    library.thumb_path(gallery, 2).with_suffix(".failed").write_bytes(b"y")
    assert await library.refresh() == 0  # the directory changed, but no thumbnail did


async def test_a_plain_page_counts_towards_completeness_and_bumps_the_revision(library) -> None:
    gallery = await library.add(506, PAGES[:3], thumbs=False)
    await library.refresh()

    library.thumb(gallery, 1, 0)
    await library.refresh()

    row = await library.row(gallery)
    assert (row.looks_count, row.revision) == (1, 2)


# -- replaced and repacked files ----------------------------------------------


async def test_a_replaced_page_does_not_take_the_old_thumbnail(library) -> None:
    gallery = await library.add(507, PAGES[:6])
    await library.refresh()

    await library.replace(gallery, [*PAGES[:2], "a different page altogether", *PAGES[3:6]])
    await library.refresh()

    kept = [seeded(label) for label in PAGES[:6]]
    kept[2] = 0
    row = await library.row(gallery)
    assert looks_of(row) == kept
    assert row.looks_count == 5


async def test_the_old_thumbnail_stays_rejected_on_later_rounds(library) -> None:
    gallery = await library.add(508, PAGES[:6], thumbs=False)
    for index in range(5):
        library.thumb(gallery, index, PAGES[index])
    await library.refresh()
    await library.replace(gallery, [*PAGES[:2], "a different page altogether", *PAGES[3:6]])
    await library.refresh()

    library.thumb(gallery, 5, PAGES[5])  # another page appears: the directory is re-read
    await library.refresh()

    row = await library.row(gallery)
    assert looks_of(row)[2] == 0
    assert row.looks_count == 5

    library.thumb_path(gallery, 2).unlink()
    library.thumb(gallery, 2, "regenerated")
    later = time.time_ns() + 3_000_000_000
    os.utime(library.thumb_path(gallery, 2), ns=(later, later))
    await library.refresh()
    assert looks_of(await library.row(gallery))[2] == seeded("regenerated")


async def test_an_older_file_put_in_its_place_does_not_take_the_old_thumbnails(library) -> None:
    gallery = await library.add(640, PAGES[:6])
    await library.refresh()

    await library.replace(gallery, OTHER[:6])
    earlier = time.time_ns() - 30 * 24 * 3600 * 1_000_000_000
    async with library.factory() as session, session.begin():
        row = await session.get(Gallery, gallery)
        os.utime(row.storage_path, ns=(earlier, earlier))
        row.storage_mtime_ns = earlier
    await library.refresh()

    row = await library.row(gallery)
    assert looks_of(row) == [0] * 6

    library.thumb_path(gallery, 2).unlink()
    library.thumb(gallery, 2, OTHER[2])
    await library.refresh()
    assert looks_of(await library.row(gallery)) == [0, 0, seeded(OTHER[2]), 0, 0, 0]


async def test_repacking_the_same_pages_keeps_the_hashes(library) -> None:
    gallery = await library.add(509, PAGES[:6])
    library.thumb(gallery, 4, 0)
    await library.refresh()
    before = await library.row(gallery)

    await library.replace(gallery, PAGES[:6])
    assert await library.refresh() == 1

    after = await library.row(gallery)
    assert (after.looks, after.looks_count) == (before.looks, 6)
    assert after.revision == before.revision


async def test_a_folder_whose_signature_alone_changed_loses_no_look(library) -> None:
    # A cold archive records a signature the scanner computes differently.
    gallery = await library.add(527, PAGES[:6], storage_type="folder", thumbs=False)
    for index in range(4):
        library.thumb(gallery, index, PAGES[index])
    library.thumb(gallery, 4, 0)
    await library.refresh()
    await library.fill()
    before = await library.row(gallery)
    assert (before.looks_count, before.keys_exact) == (5, True)

    await library.change(gallery, storage_signature="sig-rescanned")
    assert await library.refresh() == 1

    after = await library.row(gallery)
    assert (after.looks, after.looks_count) == (before.looks, 5)
    await library.fill()
    after = await library.row(gallery)
    assert (after.looks, after.looks_count, after.page_keys) == (before.looks, 5, before.page_keys)


async def test_a_new_algorithm_version_collects_a_complete_gallery_again(
    library, monkeypatch
) -> None:
    gallery = await library.add(510, PAGES[:5])
    await library.refresh()
    before = await library.row(gallery)
    assert before.looks_count == before.page_count

    real = fp.look_hash
    monkeypatch.setattr(fp, "look_hash", lambda gray: real(gray) ^ 1)
    monkeypatch.setattr(fp, "ALGO_VERSION", fp.ALGO_VERSION + 1)
    assert await library.refresh() == 1

    after = await library.row(gallery)
    assert after.algo == before.algo + 1
    assert after.revision == before.revision + 1
    assert looks_of(after) == [value ^ 1 for value in looks_of(before)]
    assert await library.refresh() == 0


# -- what the title, tags, favourites and chains say ---------------------------


async def test_metadata_changes_bump_the_revision(library) -> None:
    gallery = await library.add(511, PAGES[:3])
    await library.refresh()

    async with library.factory() as session, session.begin():
        session.add(FavoriteItem(favcat=0, gid=511, token="t", title="x", url="u"))
    assert await library.refresh() == 1

    async with library.factory() as session, session.begin():
        session.add(GalleryMetadata(gid=511, parent_gid=400))
    assert await library.refresh() == 1

    await library.change(gallery, title="Another Made Up Title Entirely")
    assert await library.refresh() == 1

    await library.change(gallery, gid=9511)  # a version update swaps the gid in place
    assert await library.refresh() == 1
    assert (await library.row(gallery)).revision == 5
    assert await library.refresh() == 0


def test_version_chains_are_named_after_their_smallest_gid() -> None:
    assert fp.version_chains([(30, 20), (20, 10), (7, 8)]) == {30: 10, 20: 10, 10: 10, 7: 7, 8: 7}


# -- validity ------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["trashed", "expunged"])
async def test_an_inactive_gallery_loses_its_row_and_links_and_comes_back(library, flag) -> None:
    gallery = await library.add(512, PAGES[:5])
    await library.add(513, PAGES[5:10])
    await library.add(514, PAGES[10:15])
    await library.refresh()
    before = await library.row(gallery)
    async with library.factory() as session, session.begin():
        session.add_all(
            DuplicateLink(gid_a=a, gid_b=b, tier="version", kind="near")
            for a, b in [(512, 513), (400, 512), (513, 514)]
        )

    await library.change(gallery, **{flag: True})
    await library.refresh()

    assert await library.row(gallery) is None
    async with library.factory() as session:
        left = (await session.scalars(select(DuplicateLink))).all()
    assert [(link.gid_a, link.gid_b) for link in left] == [(513, 514)]

    await library.change(gallery, **{flag: False})
    assert await library.refresh() == 1
    assert evidence(await library.row(gallery)) == evidence(before)


# -- errors --------------------------------------------------------------------


async def test_a_missing_file_is_retried_after_the_interval(library) -> None:
    gallery = await library.add(515, PAGES[:5])
    path = library.root / "515.cbz"
    hidden = library.root / "hidden"
    path.rename(hidden)

    assert await library.refresh() == 1
    row = await library.row(gallery)
    assert (row.error, row.keys_exact, row.page_count, row.revision) == ("missing", False, 5, 1)
    assert row.page_keys == sizes_of(*PAGES[:5])
    assert row.looks_count == row.page_count  # complete, so only the error makes it stale

    hidden.rename(path)
    assert await library.refresh() == 0  # inside the retry interval

    await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    assert await library.refresh() == 1
    row = await library.row(gallery)
    assert (row.error, row.page_keys, row.revision) == (None, keys_of(*PAGES[:5]), 2)
    assert row.looks_count == 5


async def test_a_damaged_complete_gallery_keeps_its_evidence_and_is_retried(library) -> None:
    gallery = await library.add(516, PAGES[:5])
    await library.refresh()
    before = await library.row(gallery)

    (library.root / "516.cbz").write_bytes(b"not a zip")
    await library.change(gallery, storage_signature="sig-damaged")
    await library.refresh()

    row = await library.row(gallery)
    assert (row.error, row.source_sig, row.keys_exact) == ("unreadable", "sig-damaged", False)
    assert page_sizes(row.page_keys) == sizes_of(*PAGES[:5])
    assert row.looks_count == 0  # nothing proves the old looks belong to this file

    library._write(library.root / "516.cbz", PAGES[:5], "cbz")
    await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    assert await library.refresh() == 1
    row = await library.row(gallery)
    assert (row.error, row.page_keys) == (None, before.page_keys)
    assert (row.looks, row.looks_count) == (before.looks, 5)  # the same pages after all


async def test_a_page_list_that_changed_while_unreadable_claims_no_checksums(library) -> None:
    gallery = await library.add(529, PAGES[:5])
    await library.refresh()

    await library.replace(gallery, PAGES[:6])
    (library.root / "529.cbz").write_bytes(b"not a zip")
    await library.refresh()

    row = await library.row(gallery)
    assert (row.error, row.page_count, row.keys_exact) == ("unreadable", 6, False)
    assert page_sizes(row.page_keys) == sizes_of(*PAGES[:6])


async def test_thumbnails_of_a_gallery_first_seen_as_missing_are_not_lost(library) -> None:
    gallery = await library.add(528, PAGES[:4])
    path = library.root / "528.cbz"
    path.rename(library.root / "away")
    await library.refresh()
    assert (await library.row(gallery)).looks_count == 4

    (library.root / "away").rename(path)
    await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    await library.refresh()
    row = await library.row(gallery)
    assert (row.looks_count, row.page_keys) == (4, keys_of(*PAGES[:4]))


async def test_a_gallery_without_page_rows_says_so(library) -> None:
    gallery = await library.add(517, [], thumbs=False)

    await library.refresh()

    row = await library.row(gallery)
    assert (row.error, row.page_count, row.page_keys) == ("no_pages", 0, [])
    assert await library.refresh() == 0


async def test_one_gallery_that_blows_up_does_not_stop_the_others(
    library, monkeypatch, caplog
) -> None:
    first = await library.add(518, PAGES[:3])
    second = await library.add(519, PAGES[3:6])
    real = fp._collect

    def collect(source, *args, **kwargs):
        if source.gallery_id == first:
            raise MemoryError("too big")
        return real(source, *args, **kwargs)

    monkeypatch.setattr(fp, "_collect", collect)
    with caplog.at_level(logging.ERROR, logger=fp.__name__):
        assert await library.refresh(limit=1) == 1

    assert set(await library.rows()) == {second}
    assert caplog.records


def cut_short_jpeg() -> bytes:
    out = io.BytesIO()
    Image.frombytes("L", (240, 352), bytes(range(256)) * 330).save(out, format="JPEG")
    return out.getvalue()[: out.tell() * 3 // 5]


async def test_a_long_gallery_hashed_by_several_threads_keeps_every_look_in_its_place(
    library, monkeypatch
) -> None:
    labels = [f"long-{index}" for index in range(240)]
    gallery = await library.add(530, labels, thumbs=False)
    expected = []
    for index, label in enumerate(labels):
        kind = index % 8
        if kind == 3:
            expected.append(0)
        elif kind == 5:
            library.thumb_path(gallery, index).write_bytes(cut_short_jpeg())
            expected.append(0)
        elif kind == 6:
            library.thumb(gallery, index, 0)
            expected.append(1)
        else:
            library.thumb(gallery, index, label)
            expected.append(seeded(label))
    running: set[str] = set()
    peak: list[int] = []
    real = fp._hash_thumbnail

    def hash_finishing_out_of_order(path):
        running.add(threading.current_thread().name)
        peak.append(len(running))
        time.sleep(0.001 * (3 - int(path.stem) % 4))
        running.discard(threading.current_thread().name)
        return real(path)

    monkeypatch.setattr(fp, "_hash_thumbnail", hash_finishing_out_of_order)

    assert await library.refresh() == 1

    assert looks_of(await library.row(gallery)) == expected
    assert max(peak) == 2


async def test_a_look_that_runs_out_of_memory_fails_its_own_gallery_only(
    library, monkeypatch, caplog
) -> None:
    first = await library.add(531, PAGES[:3])
    second = await library.add(532, PAGES[3:6])
    real = fp._hash_thumbnail

    def hash_or_fail(path):
        if path == library.thumb_path(first, 1):
            raise MemoryError("too big")
        return real(path)

    monkeypatch.setattr(fp, "_hash_thumbnail", hash_or_fail)
    with caplog.at_level(logging.ERROR, logger=fp.__name__):
        assert await library.refresh() == 1

    assert set(await library.rows()) == {second}
    assert looks_of(await library.row(second)) == [seeded(label) for label in PAGES[3:6]]
    assert caplog.records


# -- folders -------------------------------------------------------------------


async def test_a_folder_starts_with_sizes_and_gets_checksums(library) -> None:
    gallery = await library.add(520, PAGES[:5], storage_type="folder")
    await library.refresh()
    row = await library.row(gallery)
    assert (row.keys_exact, row.page_keys) == (False, [len(page_bytes(x)) for x in PAGES[:5]])

    assert await library.fill() == 1

    row = await library.row(gallery)
    assert (row.keys_exact, row.page_keys) == (True, keys_of(*PAGES[:5]))
    assert (row.looks_count, row.revision) == (5, 2)
    assert await library.fill() == 0
    assert await library.refresh() == 0

    # Re-reading thumbnails later must not fall back to sizes.
    library.thumb_path(gallery, 0).unlink()
    library.thumb(gallery, 0, PAGES[0])
    await library.change(gallery, title="Another Made Up Title Entirely")
    await library.refresh()
    assert (await library.row(gallery)).keys_exact is True


async def test_a_folder_spread_over_two_disks_is_read_from_both_at_once(
    library, monkeypatch
) -> None:
    labels = [f"spread-{index}" for index in range(12)]
    gallery = await library.add(540, labels, storage_type="folder")
    await library.refresh()
    monkeypatch.setattr(fp, "disk_of", lambda file: "ab"[int(file.stem) % 2])
    other_disk_done = threading.Event()
    held_back: list[str] = []
    left_on_other = set(range(1, 12, 2))
    real = fp._file_key

    def file_key(folder, name):
        page = int(Path(name).stem)
        if page % 2:
            key = real(folder, name)
            left_on_other.discard(page)
            if not left_on_other:
                other_disk_done.set()
            return key
        if not other_disk_done.wait(5):
            held_back.append(name)
        return real(folder, name)

    monkeypatch.setattr(fp, "_file_key", file_key)

    assert await library.fill() == 1

    row = await library.row(gallery)
    assert (row.page_keys, row.keys_exact, row.error) == (keys_of(*labels), True, None)
    assert not held_back
    assert fp._disk_lanes["a"].limit is not fp._disk_lanes["b"].limit


async def test_checksums_of_a_folder_survive_a_later_thumbnail(library) -> None:
    gallery = await library.add(529, PAGES[:5], storage_type="folder", thumbs=False)
    await library.refresh()
    await library.fill()
    before = await library.row(gallery)

    library.thumb(gallery, 0, PAGES[0])
    assert await library.refresh() == 1

    after = await library.row(gallery)
    assert (after.keys_exact, after.page_keys) == (True, before.page_keys)
    assert after.looks_count == 1


async def test_an_unreadable_folder_does_not_block_the_queue(library) -> None:
    broken = await library.add(521, PAGES[:3], storage_type="folder")
    healthy = await library.add(522, PAGES[3:6], storage_type="folder")
    await library.refresh()
    (library.root / "521" / "001.jpg").unlink()

    assert await library.fill(limit=1) == 1
    assert (await library.row(broken)).error == "unscanned"
    assert await library.fill(limit=1) == 1
    assert (await library.row(healthy)).keys_exact is True
    assert await library.fill(limit=1) == 0

    # Retrying is the queue's job: it is what bounds how many originals are read.
    revision = (await library.row(broken)).revision
    await library.age(broken, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    assert await library.refresh() == 0
    assert await library.fill() == 1
    row = await library.row(broken)
    assert (row.error, row.revision) == ("unscanned", revision)

    (library.root / "521" / "001.jpg").write_bytes(page_bytes(PAGES[1]))
    await library.age(broken, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    await library.fill()
    row = await library.row(broken)
    assert (row.error, row.keys_exact, row.page_keys) == (None, True, keys_of(*PAGES[:3]))


async def test_unpacking_an_archive_into_a_folder_keeps_the_hashes(library) -> None:
    gallery = await library.add(523, PAGES[:5])
    await library.refresh()
    before = await library.row(gallery)

    folder = library.root / "523-unpacked"
    library._write(folder, PAGES[:5], "folder")
    later = time.time_ns() + 2_000_000_000
    async with library.factory() as session, session.begin():
        row = await session.get(Gallery, gallery)
        row.storage_type, row.storage_path = "folder", str(folder)
        row.storage_signature, row.storage_mtime_ns = "sig-folder", later
        for page in await session.scalars(
            select(GalleryPage).where(GalleryPage.gallery_id == gallery)
        ):
            page.manifest = {"size": 0, "mtime_ns": later}  # as a cold restore writes it
    await library.refresh()

    row = await library.row(gallery)
    assert (row.keys_exact, page_sizes(row.page_keys)) == (False, sizes_of(*PAGES[:5]))
    assert row.looks_count == 0  # the files are newer than every thumbnail

    await library.fill()
    row = await library.row(gallery)
    assert (row.page_keys, row.looks) == (before.page_keys, before.looks)


# -- evidence never outlives the files it was read from -------------------------

OTHER = [f"PAGE-{n}" for n in range(20)]  # other content, the same sizes


def not_deletable(link) -> bool:
    return link is None or link.tier != "deletable"


async def test_checksums_from_before_a_failed_read_are_not_trusted_again(library) -> None:
    twin = await library.add(600, PAGES[:6])
    gallery = await library.add(601, PAGES[:6], storage_type="folder")
    await library.refresh()
    await library.fill()
    assert (await library.relation(twin, gallery)).tier == "deletable"

    await library.rescan_folder(gallery, OTHER, set(range(6)))
    folder, away = library.root / "601", library.root / "601-away"
    folder.rename(away)  # the mount drops out for one round
    await library.refresh()
    assert not_deletable(await library.relation(twin, gallery))

    away.rename(folder)
    await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    await library.refresh()
    await library.fill()

    row = await library.row(gallery)
    assert row.page_keys == keys_of(*OTHER[:6])
    assert not_deletable(await library.relation(twin, gallery))


@pytest.mark.parametrize("storage_type", ["cbz", "folder"])
async def test_a_page_the_scan_has_not_seen_takes_the_checksums_away(
    library, storage_type
) -> None:
    twin = await library.add(602, PAGES[:6])
    gallery = await library.add(603, PAGES[:6], storage_type=storage_type)
    path = library.root / ("603.cbz" if storage_type == "cbz" else "603")
    library._write(path, PAGES[:7], storage_type)  # a seventh page, not rescanned

    await library.refresh()
    await library.fill()

    row = await library.row(gallery)
    assert (row.keys_exact, row.error, row.page_count) == (False, "unscanned", 6)
    assert not_deletable(await library.relation(twin, gallery))


async def test_a_new_algorithm_version_reads_the_folder_again(library, monkeypatch) -> None:
    twin = await library.add(604, PAGES[:6])
    gallery = await library.add(605, PAGES[:6], storage_type="folder")
    await library.refresh()
    await library.fill()
    (library.root / "605" / "000.jpg").write_bytes(page_bytes(OTHER[0]))  # silently
    read = []
    real = fp._file_key
    monkeypatch.setattr(fp, "_file_key", lambda *args: read.append(args) or real(*args))
    monkeypatch.setattr(fp, "ALGO_VERSION", fp.ALGO_VERSION + 1)

    await library.refresh()
    assert not_deletable(await library.relation(twin, gallery))
    await library.fill()

    row = await library.row(gallery)
    assert len(read) == 6
    assert (row.algo, row.page_keys) == (fp.ALGO_VERSION, keys_of(OTHER[0], *PAGES[1:6]))
    assert (looks_of(row)[0], row.looks_count) == (0, 5)  # the changed page lost its look
    assert not_deletable(await library.relation(twin, gallery))


async def test_old_looks_do_not_follow_a_new_page_list_through_a_failed_read(library) -> None:
    twin = await library.add(606, PAGES[:6])
    gallery = await library.add(607, PAGES[:6])
    await library.refresh()

    await library.replace(gallery, OTHER[:7])
    (library.root / "607.cbz").write_bytes(b"not a zip")
    await library.refresh()
    assert (await library.row(gallery)).looks_count == 0

    library._write(library.root / "607.cbz", OTHER[:7], "cbz")
    await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    await library.refresh()

    row = await library.row(gallery)
    assert (row.page_keys, row.looks_count) == (keys_of(*OTHER[:7]), 0)
    assert not_deletable(await library.relation(twin, gallery))


async def test_one_unlistable_thumbnail_directory_does_not_stop_the_rest(
    library, monkeypatch
) -> None:
    broken = await library.add(608, PAGES[:4], thumbs=False)
    healthy = await library.add(609, PAGES[4:8], thumbs=False)
    library.thumb(broken, 0, PAGES[0])
    library.thumb(healthy, 0, PAGES[4])
    await library.refresh()

    later_on = await library.add(610, PAGES[8:12])
    library.thumb(broken, 1, PAGES[1])
    library.thumb(healthy, 1, PAGES[5])
    bad = {str(library.thumbs / str(broken)), str(library.thumbs / str(later_on))}
    real = os.scandir

    def scandir(path):
        if str(path) in bad:
            raise PermissionError(13, "denied", str(path))
        return real(path)

    with monkeypatch.context() as patched:
        patched.setattr(fp.os, "scandir", scandir)
        await library.refresh()
        assert (await library.row(healthy)).looks_count == 2
        assert (await library.row(broken)).looks_count == 1
        row = await library.row(later_on)
        assert (row.keys_exact, row.looks_count) == (True, 0)

    await library.refresh()  # readable again: nothing was written off
    assert (await library.row(broken)).looks_count == 2
    assert (await library.row(later_on)).looks_count == 4


async def test_failed_folders_are_retried_only_through_the_queue(library, monkeypatch) -> None:
    folders = [
        await library.add(611 + n, PAGES[n * 3 : n * 3 + 3], storage_type="folder")
        for n in range(3)
    ]
    await library.refresh()
    real = fp._file_key

    def unplugged(folder, name):
        raise OSError(5, "input/output error")

    monkeypatch.setattr(fp, "_file_key", unplugged)
    assert await library.fill() == 3
    for gallery in folders:
        await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    read = []
    monkeypatch.setattr(fp, "_file_key", lambda *args: read.append(args) or real(*args))

    await library.refresh()
    assert read == []
    assert await library.fill(limit=1) == 1
    assert len(read) == 3  # one folder's pages, not everything that had failed


async def test_a_rejected_plain_thumbnail_stays_rejected(library) -> None:
    gallery = await library.add(614, PAGES[:6], thumbs=False)
    for index in range(6):
        library.thumb(gallery, index, 0 if index == 2 else PAGES[index])
    await library.refresh()
    assert looks_of(await library.row(gallery))[2] == 1
    await library.replace(gallery, [*PAGES[:2], "a different page altogether", *PAGES[3:6]])
    await library.refresh()
    assert (await library.row(gallery)).looks_count == 5

    async with library.factory() as session, session.begin():
        session.add(FavoriteItem(favcat=0, gid=614, token="t", title="x", url="u"))
    assert await library.refresh() == 1

    row = await library.row(gallery)
    assert (looks_of(row)[2], row.looks_count) == (0, 5)


async def test_a_same_sized_new_page_loses_its_old_look_once_checksums_arrive(library) -> None:
    gallery = await library.add(615, PAGES[:6], storage_type="folder")
    await library.refresh()
    await library.fill()

    await library.rescan_folder(gallery, [*PAGES[:2], OTHER[2], *PAGES[3:6]], {2})
    await library.refresh()
    await library.fill()

    row = await library.row(gallery)
    expected = [seeded(label) for label in PAGES[:6]]
    expected[2] = 0
    assert (looks_of(row), row.keys_exact) == (expected, True)


async def test_a_cold_restored_folder_gets_its_looks_back_with_the_checksums(library) -> None:
    gallery = await library.add(616, PAGES[:6], storage_type="folder", thumbs=False)
    for index in range(5):
        library.thumb(gallery, index, 0 if index == 1 else PAGES[index])
    await library.refresh()
    await library.fill()
    before = await library.row(gallery)

    await library.rescan_folder(gallery, PAGES, set(range(6)))  # same bytes, new file times
    await library.refresh()
    await library.change(gallery, title="Another Made Up Title Entirely")
    await library.refresh()  # an unrelated round in between forgets nothing
    assert (await library.row(gallery)).looks_count == 0
    await library.fill()

    row = await library.row(gallery)
    assert (row.looks, row.looks_count, row.page_keys) == (before.looks, 5, before.page_keys)


@pytest.mark.parametrize("read_fails_first", [False, True])
async def test_old_looks_do_not_move_up_when_folder_pages_are_removed(
    library, monkeypatch, read_fails_first
) -> None:
    removed = await library.add(620, PAGES[:4])
    gallery = await library.add(621, PAGES[:8], storage_type="folder")
    await library.refresh()
    await library.fill()

    await library.drop_pages(gallery, {0, 1, 2, 3})
    await library.refresh()
    if read_fails_first:
        with monkeypatch.context() as patched:
            patched.setattr(fp, "_file_key", lambda *args: (_ for _ in ()).throw(OSError(5, "x")))
            await library.fill()
        await library.age(gallery, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    await library.fill()

    row = await library.row(gallery)
    assert (row.page_keys, row.looks_count) == (keys_of(*PAGES[4:8]), 0)
    assert await library.relation(removed, gallery) is None


async def test_removing_the_last_folder_pages_keeps_the_looks_of_the_others(library) -> None:
    gallery = await library.add(622, PAGES[:6], storage_type="folder")
    await library.refresh()
    await library.fill()

    await library.drop_pages(gallery, {4, 5})
    await library.refresh()
    await library.fill()

    row = await library.row(gallery)
    assert looks_of(row) == [seeded(label) for label in PAGES[:4]]


def unlistable(monkeypatch, *directories: Path) -> None:
    bad = {str(directory) for directory in directories}
    real = os.scandir

    def scandir(path):
        if str(path) in bad:
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(fp.os, "scandir", scandir)


async def test_a_gallery_that_cannot_be_read_or_listed_waits_like_any_other(
    library, monkeypatch
) -> None:
    broken = await library.add(623, PAGES[:3], storage_type="folder")
    healthy = await library.add(624, PAGES[3:6], storage_type="folder")
    (library.root / "623").rename(library.root / "gone")
    unlistable(monkeypatch, library.thumbs / str(broken))
    await library.refresh()
    assert (await library.row(broken)).error == "missing"

    assert await library.fill(limit=1) == 1

    assert (await library.row(healthy)).keys_exact


async def test_thumbnails_not_listed_are_looked_for_again(library, monkeypatch) -> None:
    gallery = await library.add(625, PAGES[:4], storage_type="folder", thumbs=False)
    await library.refresh()
    for index, label in enumerate(PAGES[:4]):
        library.thumb(gallery, index, label)
    with monkeypatch.context() as patched:
        unlistable(patched, library.thumbs / str(gallery))
        await library.fill()
    row = await library.row(gallery)
    assert (row.keys_exact, row.looks_count) == (True, 0)

    assert await library.refresh() == 1

    assert (await library.row(gallery)).looks_count == 4


async def test_an_unrelated_change_keeps_the_folder_read_error_and_its_delay(
    library, monkeypatch
) -> None:
    broken = await library.add(626, PAGES[:3], storage_type="folder")
    healthy = await library.add(627, PAGES[3:6], storage_type="folder")
    await library.refresh()
    with monkeypatch.context() as patched:
        patched.setattr(fp, "_file_key", lambda *args: (_ for _ in ()).throw(OSError(5, "x")))
        assert await library.fill(limit=1) == 1
    failed = await library.row(broken)

    async with library.factory() as session, session.begin():
        session.add(FavoriteItem(favcat=0, gid=626, token="t", title="x", url="u"))
    assert await library.refresh() == 1
    row = await library.row(broken)
    assert (row.error, row.updated_at) == ("unreadable", failed.updated_at)
    assert await library.fill(limit=1) == 1
    assert (await library.row(healthy)).keys_exact

    await library.age(broken, timedelta(seconds=fp.DEDUP_ERROR_RETRY_SECONDS + 1))
    assert await library.fill() == 1
    row = await library.row(broken)
    assert (row.error, row.keys_exact) == (None, True)


async def test_old_checksums_above_the_sizes_do_not_hide_a_title_match(library) -> None:
    title = "Same Made Up Title"
    first = await library.add(628, PAGES[:6], storage_type="folder", title=title)
    second = await library.add(629, OTHER[:6], storage_type="folder", title=title)
    async with library.factory() as session, session.begin():
        for page in await session.scalars(select(GalleryPage)):
            page.manifest = {**page.manifest, "size": 0}  # as a cold restore records it
    for gallery in (first, second):
        library.thumb_path(gallery, 5).unlink()  # incomplete looks: the files are read again
    await library.refresh()
    await library.fill()
    for gid in (628, 629):
        (library.root / str(gid)).rename(library.root / f"gone-{gid}")
    async with library.factory() as session, session.begin():
        session.add_all(
            FavoriteItem(favcat=0, gid=gid, token="t", title="x", url="u") for gid in (628, 629)
        )
    await library.refresh()
    row = await library.row(first)
    assert row.error == "missing" and any(key >> 32 for key in row.page_keys)

    link = await library.relation(first, second, title=title)

    assert link is not None and (link.tier, link.kind) == ("review", "title")


# -- author block limit ---------------------------------------------------------


async def test_an_author_over_the_limit_is_skipped_for_everyone(
    library, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(fp, "AUTHOR_BLOCK_LIMIT", 2)
    first = await library.add(524, PAGES[:3], artists=("busy", "quiet"))
    second = await library.add(525, PAGES[3:6], artists=("busy",))
    await library.refresh()
    before = await library.rows()
    assert [row.author_skipped for row in before.values()] == [[], []]

    third = await library.add(526, PAGES[6:9], artists=("busy",))
    with caplog.at_level(logging.WARNING, logger=fp.__name__):
        assert await library.refresh() == 1

    rows = await library.rows()
    assert [rows[i].author_skipped for i in (first, second, third)] == [["busy"]] * 3
    for gallery in (first, second):
        assert rows[gallery].revision == before[gallery].revision + 1
        # The counter update is not a check of the evidence.
        assert rows[gallery].updated_at == before[gallery].updated_at
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert await library.refresh() == 0

    await library.change(third, trashed=True)
    await library.refresh()
    fallen = await library.rows()
    assert [row.author_skipped for row in fallen.values()] == [[], []]
    assert fallen[first].revision == rows[first].revision + 1


# -- interruption ----------------------------------------------------------------


async def test_an_interrupted_run_resumes_and_ends_like_a_whole_one(
    library, monkeypatch
) -> None:
    ids = [await library.add(530 + n, PAGES[n : n + 4]) for n in range(3)]
    real = fp._collect

    def stop_at_second(source, *args, **kwargs):
        if source.gallery_id == ids[1]:
            raise asyncio.CancelledError
        return real(source, *args, **kwargs)

    monkeypatch.setattr(fp, "_collect", stop_at_second)
    with pytest.raises(asyncio.CancelledError):
        await library.refresh()
    done = await library.rows()
    assert set(done) == {ids[0]}

    monkeypatch.setattr(fp, "_collect", real)
    assert await library.refresh() == 2
    resumed = await library.rows()
    assert resumed[ids[0]].updated_at == done[ids[0]].updated_at

    async with library.factory() as session, session.begin():
        for row in await session.scalars(select(GalleryFingerprint)):
            await session.delete(row)
    assert await library.refresh() == 3
    whole = await library.rows()
    assert {i: evidence(r) for i, r in whole.items()} == {
        i: evidence(r) for i, r in resumed.items()
    }


async def test_limit_bounds_one_call(library) -> None:
    for n in range(3):
        await library.add(540 + n, PAGES[n : n + 3])

    assert [await library.refresh(limit=2) for _ in range(3)] == [2, 1, 0]


# -- the store interface -----------------------------------------------------------


async def test_store_fingerprint_reports_whether_relations_are_stale(library) -> None:
    gallery = await library.add(550, PAGES[:2], thumbs=False)
    given = fp.FingerprintInput(
        source_sig="s",
        page_count=2,
        page_keys=keys_of(*PAGES[:2]),
        keys_exact=True,
        looks=bytes(64),
        looks_count=0,
        title="A Long Enough Made Up Title",
        title_jpn=None,
        authors=["Zed", "amy", "amy"],
        chain=None,
        favorited=False,
    )

    async def store() -> bool:
        async with library.factory() as session, session.begin():
            return await fp.store_fingerprint(session, gallery, given)

    assert await store() is True
    assert await store() is False
    row = await library.row(gallery)
    assert (row.author_keys, row.revision) == (["amy", "zed"], 1)


# -- settings ----------------------------------------------------------------------


def test_the_two_settings_exist_and_validate_their_values() -> None:
    assert Settings().dedup_worker_enabled is False
    assert Settings().dedup_engine == "title"
    assert {"dedup_worker_enabled", "dedup_engine"} <= EDITABLE_SETTINGS
    assert SettingsRequest(dedup_engine="content").dedup_engine == "content"
    with pytest.raises(ValidationError):
        SettingsRequest(dedup_engine="magic")
    with pytest.raises(ValidationError):
        Settings(dedup_engine="magic")


def test_saved_settings_reach_the_public_view() -> None:
    from galleryvault.services.settings_service import settings_public, update_runtime_settings

    update_runtime_settings({"dedup_worker_enabled": True, "dedup_engine": "content"})

    public = settings_public()
    assert (public["dedup_worker_enabled"], public["dedup_engine"]) == (True, "content")


# -- reading a gallery as it is now ---------------------------------------------

MEMBERS = {
    "10.jpg": "ten",
    "2.jpg": "two",
    "1.jpg": "one",
    "notes.txt": "notes",
    ".hidden.jpg": "hidden",
    "__MACOSX/._1.jpg": "resource-fork",
}
IN_ORDER = ("one", "two", "ten")


def write_zip(path: Path, members: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, label in members.items():
            archive.writestr(name, page_bytes(label))
    return path


def write_folder(path: Path, members: dict[str, str]) -> Path:
    path.mkdir()
    for name, label in members.items():
        if "/" not in name:
            (path / name).write_bytes(page_bytes(label))
    return path


def write_7z(path: Path, members: dict[str, str]) -> Path:
    with py7zr.SevenZipFile(path, "w") as archive:
        for name, label in members.items():
            archive.writestr(page_bytes(label), name)
    return path


@pytest.mark.parametrize(
    ("storage_type", "write"),
    [
        ("cbz", write_zip),
        ("folder", write_folder),
        ("ehviewer_dir", write_folder),
        ("jhentai_dir", write_folder),
        ("7z", write_7z),
    ],
)
def test_page_keys_are_read_from_the_files(tmp_path, storage_type, write) -> None:
    path = write(tmp_path / "gallery", MEMBERS)

    assert fp.read_page_keys(path, storage_type) == tuple(keys_of(*IN_ORDER))


def test_nothing_readable_means_no_page_keys(tmp_path) -> None:
    damaged = tmp_path / "damaged.cbz"
    damaged.write_bytes(b"not a zip")
    empty = write_zip(tmp_path / "empty.cbz", {"notes.txt": "notes"})

    assert fp.read_page_keys(tmp_path / "gone.cbz", "cbz") is None
    assert fp.read_page_keys(tmp_path / "gone", "folder") is None
    assert fp.read_page_keys(damaged, "cbz") is None
    assert fp.read_page_keys(empty, "cbz") is None
    assert fp.read_page_keys(damaged, "pdf") is None


def test_a_directory_without_checksums_proves_nothing(tmp_path) -> None:
    # AES-encrypted members carry CRC 0: pages of equal size must not look equal.
    path = write_zip(tmp_path / "sealed.cbz", {"1.jpg": "one", "2.jpg": "two"})
    data = bytearray(path.read_bytes())
    start = data.find(b"PK\x01\x02")
    while start != -1:
        data[start + 16 : start + 20] = bytes(4)
        start = data.find(b"PK\x01\x02", start + 4)
    path.write_bytes(bytes(data))

    assert fp.read_page_keys(path, "cbz") is None


def test_a_page_linking_outside_the_gallery_is_not_read(tmp_path) -> None:
    (tmp_path / "elsewhere.jpg").write_bytes(page_bytes("one"))
    folder = tmp_path / "gallery"
    folder.mkdir()
    (folder / "1.jpg").symlink_to(tmp_path / "elsewhere.jpg")

    assert fp.read_page_keys(folder, "folder") is None


class Severable:
    def __init__(self, factory) -> None:
        url = make_url(factory.kw["bind"].url).set(host="127.0.0.1", port=1, query={})
        self._current = factory
        self._dead = async_sessionmaker(create_async_engine(url))

    def __call__(self):
        return self._current()

    def sever(self) -> None:
        self._current = self._dead


async def test_a_database_that_cannot_be_reached_stops_the_refresh(
    library, monkeypatch, caplog
) -> None:
    for gid in (641, 642, 643):
        await library.add(gid, PAGES[:3])
    factory = Severable(library.factory)
    collected, real = [], fp._collect

    def cut_off(*args):
        collected.append(True)
        factory.sever()
        return real(*args)

    monkeypatch.setattr(fp, "_collect", cut_off)

    with pytest.raises(OSError):
        await fp.refresh_fingerprints(factory, thumbs_root=library.thumbs)

    assert len(collected) == 1
    assert "Fingerprint failed" not in caplog.messages


async def test_a_file_error_stops_only_its_own_gallery(library, monkeypatch) -> None:
    first = await library.add(644, PAGES[:3])
    others = [await library.add(gid, PAGES[:3]) for gid in (645, 646)]
    real = fp._collect

    def denied(source, *args):
        if source.gallery_id == first:
            raise PermissionError("made up")
        return real(source, *args)

    monkeypatch.setattr(fp, "_collect", denied)

    assert await library.refresh() == 2
    assert await library.row(first) is None
    assert [await library.row(gallery) is not None for gallery in others] == [True, True]
