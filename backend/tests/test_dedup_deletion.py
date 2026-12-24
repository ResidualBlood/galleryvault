"""Deleting a duplicate and keeping another (docs/specs/dedup-series.md §8.5, §13).

Assertions 13 and 25.  Every gallery deleted or refused here is made of files the
test wrote under ``tmp_path``; every refusal checks that they are still there.
"""

# ruff: noqa: F811 - fixtures imported from test_local_delete_lock

from __future__ import annotations

import asyncio
import contextlib
import zipfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from test_dedup_copies import add_comment, zip64
from test_local_delete_lock import (  # noqa: F401 - fixtures
    _Cloud,
    _terminate_lock_holder,
    _try_in_other_task,
    admin,
    held_elsewhere,
    private_lock_key,
    short_wait,
    world,
)

from galleryvault.app import dependencies
from galleryvault.app.main import app
from galleryvault.db.models import (
    DuplicateGroup,
    FavoriteItem,
    Gallery,
    GalleryTag,
    LocalList,
    LocalListItem,
    ReadingProgress,
    Series,
    SeriesCloudExclusion,
    SeriesItem,
    SeriesItemRemoval,
    Tag,
)
from galleryvault.db.repositories import dedup_transfer
from galleryvault.db.repository import FavoritesRepository
from galleryvault.services import deletion as local_deletion
from galleryvault.services.dedup import deletion
from galleryvault.services.dedup.deletion import InvalidDeleteRequest, delete_redundant
from galleryvault.services.deletion import LocalDeleteBusy

PAGES = [b"page one", b"page two", b"page three"]


async def run(world, *pairs, remove_favorite: bool = False) -> list:
    items = [(v.gid, k.gid) for v, k in pairs]
    return await delete_redundant(world.factory, items, remove_favorite=remove_favorite)


async def pair(world, pages=PAGES, keeper_pages=PAGES, **keeper_fields):
    """(V, K): V's pages are all in K unless the caller says otherwise."""
    doomed = await world.gallery(list(pages))
    keeper = await world.gallery(list(keeper_pages), **keeper_fields)
    return doomed, keeper


async def assert_kept(world, *galleries) -> None:
    for gallery in galleries:
        assert gallery.path.exists(), gallery.path
        row = await world.row(gallery.id)
        assert row is not None and not row.trashed


async def assert_deleted(world, gallery) -> None:
    assert not gallery.path.exists()
    assert await world.row(gallery.id) is None


def outcome(results) -> list[tuple[str, str | None]]:
    return [(r.status, r.reason) for r in results]


async def change_row(world, gallery, **values) -> None:
    async with world.factory() as session, session.begin():
        row = await session.get(Gallery, gallery.id)
        if not values:
            await session.delete(row)
        for name, value in values.items():
            setattr(row, name, value)


def during_review(monkeypatch, action) -> None:
    """Run ``action`` once, right after the doomed copy has been read."""
    real = deletion.read_copy
    loop = asyncio.get_running_loop()
    done: list[bool] = []

    def read(path, storage_type, *, keeper):
        reading = real(path, storage_type, keeper=keeper)
        if not keeper and not done:
            done.append(True)
            asyncio.run_coroutine_threadsafe(action(), loop).result(timeout=20)
        return reading

    monkeypatch.setattr(deletion, "read_copy", read)


@contextlib.asynccontextmanager
async def recorded_copy(world, gallery, second: Path):
    """The scanner's record that ``gallery``'s gid also lives at ``second``."""
    key = str(gallery.gid)
    async with world.factory() as session, session.begin():
        session.add(
            DuplicateGroup(
                kind="same_gid",
                group_key=key,
                status="open",
                member_gids=[gallery.gid],
                legacy_keys=[],
                payload={"copies": [{"path": str(gallery.path)}, {"path": str(second)}]},
                present=True,
            )
        )
    try:
        yield
    finally:
        async with world.factory() as session, session.begin():
            await session.execute(delete(DuplicateGroup).where(DuplicateGroup.group_key == key))


# --- the plain case --------------------------------------------------------


@pytest.mark.parametrize("kind", ["cbz", "folder"])
async def test_deletes_the_contained_copy_and_nothing_else(world, kind) -> None:
    doomed = await world.gallery(PAGES[:2], kind=kind)
    keeper = await world.gallery(PAGES, kind=kind)
    (result,) = await run(world, (doomed, keeper))
    assert (result.gid, result.keeper_gid) == (doomed.gid, keeper.gid)
    assert outcome([result]) == [("deleted", None)]
    await assert_deleted(world, doomed)
    await assert_kept(world, keeper)


# --- what was shown is no longer true (assertion 13) ------------------------


async def test_keeper_removed_since_it_was_shown(world) -> None:
    for change in ("row", "file", "trashed", "expunged"):
        doomed, keeper = await pair(world)
        if change == "row":
            await change_row(world, keeper)
        elif change == "file":
            keeper.path.unlink()
        else:
            await change_row(world, keeper, **{change: True})
        assert outcome(await run(world, (doomed, keeper))) == [("rejected", "keeper_missing")]
        await assert_kept(world, doomed)


async def test_repeated_submit_reports_the_gallery_as_gone(world) -> None:
    doomed, keeper = await pair(world)
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", "gallery_missing")]
    await assert_kept(world, keeper)


@pytest.mark.parametrize("how", ["truncated", "flipped"])
async def test_damaged_keeper(world, how) -> None:
    doomed, keeper = await pair(world)
    raw = bytearray(keeper.path.read_bytes())
    if how == "truncated":
        raw = raw[: len(raw) // 2]
    else:
        raw[raw.index(PAGES[1])] ^= 0xFF
    keeper.path.write_bytes(bytes(raw))
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", "keeper_unreadable")]
    await assert_kept(world, doomed, keeper)


async def test_keeper_replaced_by_something_that_does_not_contain(world) -> None:
    doomed, keeper = await pair(world)
    world.write("replacement", [PAGES[0], b"something else"], "cbz").replace(keeper.path)
    (result,) = await run(world, (doomed, keeper))
    assert outcome([result]) == [("rejected", "not_contained")]
    assert result.detail == {"missing_pages": 2}
    await assert_kept(world, doomed, keeper)


async def test_page_without_a_checksum_is_refused(world) -> None:
    doomed, keeper = await pair(world, pages=[PAGES[0], b""], keeper_pages=PAGES)
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", "not_contained")]
    await assert_kept(world, doomed, keeper)


async def test_unreadable_doomed_copy(world) -> None:
    doomed, keeper = await pair(world)
    doomed.path.write_bytes(b"no longer a zip")
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", "gallery_unreadable")]
    await assert_kept(world, doomed, keeper)


@pytest.mark.parametrize("storage_type", ["rar", "cbr", "7z", "pdf"])
async def test_formats_that_cannot_be_accounted_for_are_refused(world, storage_type) -> None:
    path = world.library / f"made-up.{storage_type}"
    path.write_bytes(b"whatever it holds")
    other = await world.gallery(PAGES, path=path, storage_type=storage_type)
    good = await world.gallery(PAGES)
    for v, k, reason in ((other, good, "gallery"), (good, other, "keeper")):
        (result,) = await run(world, (v, k))
        assert (result.status, result.reason) == ("rejected", f"{reason}_unreadable")
        assert result.detail == {"message": "格式不支持"}
    await assert_kept(world, other, good)


async def test_zip64_is_refused_as_too_large_not_as_damaged(world) -> None:
    path = zip64(world.library / "made-up-large.cbz")
    other = await world.gallery(PAGES, path=path)
    good = await world.gallery(PAGES)
    for v, k, reason in ((other, good, "gallery"), (good, other, "keeper")):
        (result,) = await run(world, (v, k))
        assert (result.status, result.reason) == ("rejected", f"{reason}_unreadable")
        assert result.detail == {"message": "压缩包过大，暂不支持"}
    await assert_kept(world, other, good)


@pytest.mark.parametrize("where", ["", "001.jpg"], ids=["archive", "member"])
async def test_a_zip_comment_the_keeper_lacks_stops_the_deletion(world, where) -> None:
    doomed, keeper = await pair(world)
    add_comment(doomed.path, where)
    (result,) = await run(world, (doomed, keeper))
    assert (result.status, result.reason) == ("rejected", "extra_files")
    assert result.detail == {"files": ["压缩包注释"]}
    await assert_kept(world, doomed, keeper)

    add_comment(keeper.path, where)
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert not doomed.path.exists() and keeper.path.exists()


@pytest.mark.parametrize(
    ("mine", "theirs", "merged"),
    [
        ("不好看，删", "好看", "不好看，删\n好看"),
        ("收藏\n好看", "好看", "收藏\n好看"),
        ("收藏\r\n好看", "好看\n", "收藏\r\n好看"),
        ("x\na\nb", "a\nb", "x\na\nb"),
        ("b\na", "a\nb", "b\na\na\nb"),
    ],
)
def test_a_note_is_already_there_only_line_for_line(mine, theirs, merged) -> None:
    assert dedup_transfer.merged_note(mine, theirs) == merged
    assert dedup_transfer.merged_note(merged, theirs) == merged


async def test_other_same_gid_copies_block_the_deletion(world, monkeypatch) -> None:
    doomed, keeper = await pair(world)
    # Refused up front: a keeper can take minutes to read.
    monkeypatch.setattr(deletion, "read_copy", lambda *_, **__: pytest.fail("files were read"))
    second = world.write("second-copy", PAGES, "cbz")
    async with recorded_copy(world, doomed, second):
        assert outcome(await run(world, (doomed, keeper))) == [("rejected", "has_copies")]
        await assert_kept(world, doomed, keeper)
        assert second.exists()


@pytest.mark.parametrize("how", ["symlink", "nested", "hardlink"])
async def test_keeper_that_is_not_separate_from_the_doomed_copy(world, how) -> None:
    doomed = await world.gallery(PAGES, kind="folder")
    if how == "symlink":
        path = world.library / "alias"
        path.symlink_to(doomed.path, target_is_directory=True)
    elif how == "nested":
        path = doomed.path / "inner"
        path.mkdir()
        for page in doomed.path.glob("*.jpg"):
            (path / page.name).write_bytes(page.read_bytes())
    else:
        path = world.library / "hard"
        path.mkdir()
        for page in doomed.path.glob("*.jpg"):
            (path / page.name).hardlink_to(page)
    keeper = await world.gallery(PAGES, path=path)
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", "same_file")]
    await assert_kept(world, doomed, keeper)


async def test_extra_content_in_the_doomed_copy_is_refused(world) -> None:
    doomed, keeper = await pair(world)
    with zipfile.ZipFile(doomed.path, "a") as archive:
        archive.writestr("extra.mp4", b"not a page, not in the keeper")
    (result,) = await run(world, (doomed, keeper))
    assert outcome([result]) == [("rejected", "extra_files")]
    assert result.detail == {"files": ["extra.mp4"]}
    await assert_kept(world, doomed, keeper)


async def test_only_five_extra_files_are_named(world) -> None:
    doomed, keeper = await pair(world)
    with zipfile.ZipFile(doomed.path, "a") as archive:
        for index in range(7):
            archive.writestr(f"note{index}.txt", f"mine {index}")
    (result,) = await run(world, (doomed, keeper))
    assert result.detail == {"files": [f"note{i}.txt" for i in range(5)]}


# --- changes while the review is running -----------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("trash_keeper", "keeper_missing"),
        ("trash_doomed", "gallery_missing"),
        ("move_keeper", "keeper_missing"),
        ("rewrite_keeper", "keeper_unreadable"),
        ("rewrite_doomed", "gallery_unreadable"),
    ],
)
async def test_changes_during_the_review(world, monkeypatch, change, reason) -> None:
    doomed, keeper = await pair(world)

    async def action() -> None:
        if change == "trash_keeper":
            await change_row(world, keeper, trashed=True)
        elif change == "trash_doomed":
            await change_row(world, doomed, trashed=True)
        elif change == "move_keeper":
            await change_row(world, keeper, storage_path=str(world.library / "elsewhere.cbz"))
        else:
            target = keeper if change == "rewrite_keeper" else doomed
            world.write(f"new-{change}", [b"new content"], "cbz").replace(target.path)

    during_review(monkeypatch, action)
    assert outcome(await run(world, (doomed, keeper))) == [("rejected", reason)]
    assert doomed.path.exists() and keeper.path.exists()
    assert await world.row(doomed.id) is not None


async def test_copy_recorded_during_the_review_blocks_the_deletion(world, monkeypatch) -> None:
    doomed, keeper = await pair(world)
    second = world.write("late-copy", PAGES, "cbz")
    async with contextlib.AsyncExitStack() as stack:

        async def action() -> None:
            await stack.enter_async_context(recorded_copy(world, doomed, second))

        during_review(monkeypatch, action)
        assert outcome(await run(world, (doomed, keeper))) == [("rejected", "has_copies")]
    await assert_kept(world, doomed, keeper)


async def test_only_the_reviewed_copy_is_deleted(world, monkeypatch) -> None:
    # A copy recorded after the last check was never compared with the keeper.
    doomed, keeper = await pair(world)
    second = world.write("unreviewed-copy", PAGES, "cbz")
    real = local_deletion.delete_galleries_local
    async with contextlib.AsyncExitStack() as stack:

        async def record_then_delete(*args, **kwargs):
            await stack.enter_async_context(recorded_copy(world, doomed, second))
            return await real(*args, **kwargs)

        monkeypatch.setattr(deletion, "delete_galleries_local", record_then_delete)
        assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert second.exists()


async def test_keeper_damaged_between_two_items_is_not_trusted_from_cache(world) -> None:
    keeper = await world.gallery(PAGES)
    first, second = await world.gallery(PAGES), await world.gallery(PAGES)
    real = local_deletion.delete_galleries_local

    async def then_damage(*args, **kwargs):
        result = await real(*args, **kwargs)
        keeper.path.write_bytes(b"gone bad")
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(deletion, "delete_galleries_local", then_damage)
        results = await run(world, (first, keeper), (second, keeper))
    assert outcome(results) == [("deleted", None), ("rejected", "keeper_unreadable")]
    await assert_kept(world, second)


async def test_change_after_the_cloud_removal_stops_the_delete(world, monkeypatch) -> None:
    doomed, keeper = await pair(world)

    async def during() -> None:
        keeper.path.unlink()

    monkeypatch.setattr(dependencies, "get_eh_client_manager", lambda: _Cloud(during))
    assert outcome(await run(world, (doomed, keeper), remove_favorite=True)) == [
        ("failed", "delete_failed")
    ]
    await assert_kept(world, doomed)


# --- several at once (13.2, 13.3) ------------------------------------------


async def test_each_item_gets_its_own_result_and_a_keeper_is_read_once(
    world, monkeypatch
) -> None:
    keeper = await world.gallery(PAGES)
    good, bad = await world.gallery(PAGES[:1]), await world.gallery([b"elsewhere"])
    also = await world.gallery(PAGES[1:])
    reads: list[Path] = []
    real = deletion.read_copy

    def counting(path, storage_type, *, keeper):
        if keeper:
            reads.append(path)
        return real(path, storage_type, keeper=keeper)

    monkeypatch.setattr(deletion, "read_copy", counting)
    results = await run(world, (good, keeper), (bad, keeper), (also, keeper))
    assert outcome(results) == [("deleted", None), ("rejected", "not_contained"), ("deleted", None)]
    assert reads == [keeper.path]
    await assert_deleted(world, good)
    await assert_deleted(world, also)
    await assert_kept(world, bad, keeper)


@pytest.mark.parametrize("shape", ["mutual", "chain", "twice", "self", "empty", "too_many"])
async def test_self_defeating_requests_are_refused_whole(world, shape) -> None:
    a, b, c = [await world.gallery(PAGES) for _ in range(3)]
    items = {
        "mutual": [(a.gid, b.gid), (b.gid, a.gid)],
        "chain": [(a.gid, b.gid), (b.gid, c.gid)],
        "twice": [(a.gid, b.gid), (a.gid, c.gid)],
        "self": [(c.gid, b.gid), (a.gid, a.gid)],
        "empty": [],
        "too_many": [(n, a.gid) for n in range(1, 22)],
    }[shape]
    with pytest.raises(InvalidDeleteRequest):
        await delete_redundant(world.factory, items, remove_favorite=False)
    await assert_kept(world, a, b, c)


async def test_two_requests_keeping_each_other_delete_exactly_one(world) -> None:
    a, b = await pair(world)
    results = await asyncio.gather(run(world, (a, b)), run(world, (b, a)))
    assert sorted(outcome(r[0:1])[0] for r in results) == [
        ("deleted", None),
        ("rejected", "keeper_missing"),
    ]
    assert [a.path.exists(), b.path.exists()].count(True) == 1


async def test_nothing_else_can_delete_the_keeper_during_the_review(
    world, monkeypatch, short_wait
) -> None:
    doomed, keeper = await pair(world)
    refused: list[bool] = []

    async def action() -> None:
        try:
            await local_deletion.delete_galleries_local(
                [keeper.id], delete_files=True, delete_all_copies=False
            )
        except LocalDeleteBusy:
            refused.append(True)

    during_review(monkeypatch, action)
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert refused == [True]
    await assert_kept(world, keeper)


async def test_busy_lock_refuses_the_whole_request(world, short_wait) -> None:
    doomed, keeper = await pair(world)
    async with held_elsewhere():
        with pytest.raises(LocalDeleteBusy):
            await run(world, (doomed, keeper))
    await assert_kept(world, doomed, keeper)


async def test_lost_lock_stops_this_item_and_the_rest(world, monkeypatch) -> None:
    keeper = await world.gallery(PAGES)
    first, second = await world.gallery(PAGES), await world.gallery(PAGES)
    third = await world.gallery([b"would be refused if it were looked at"])
    real = deletion.read_copy
    seen: list[bool] = []

    def drop_while_reading_the_second(path, storage_type, *, keeper):
        if path == second.path and not seen:
            seen.append(True)
            _terminate_lock_holder()
        return real(path, storage_type, keeper=keeper)

    monkeypatch.setattr(deletion, "read_copy", drop_while_reading_the_second)
    results = await run(world, (first, keeper), (second, keeper), (third, keeper))
    assert outcome(results) == [
        ("deleted", None),
        ("failed", "lock_lost"),
        ("failed", "lock_lost"),
    ]
    await assert_kept(world, second, third, keeper)


async def test_lost_lock_stops_before_the_cloud_is_touched(world, monkeypatch) -> None:
    cloud = _Cloud()
    monkeypatch.setattr(dependencies, "get_eh_client_manager", lambda: cloud)
    doomed, keeper = await pair(world)
    await _favorite(world, doomed)

    async def action() -> None:
        _terminate_lock_holder()

    during_review(monkeypatch, action)
    results = await run(world, (doomed, keeper), remove_favorite=True)
    assert outcome(results) == [("failed", "lock_lost")]
    assert cloud.removed == []
    assert await _is_favorite(world, doomed)
    await assert_kept(world, doomed, keeper)


# --- the cloud ---------------------------------------------------------------


async def _favorite(world, gallery) -> None:
    async with world.factory() as session, session.begin():
        session.add(
            FavoriteItem(gid=gallery.gid, token="tok", favcat=1, title="made-up", url="made-up")
        )


async def _is_favorite(world, gallery) -> bool:
    async with world.factory() as session:
        return bool(
            await session.scalar(select(FavoriteItem.gid).where(FavoriteItem.gid == gallery.gid))
        )


async def test_favorite_is_removed_only_after_the_review_passes(world, monkeypatch) -> None:
    cloud = _Cloud()
    monkeypatch.setattr(dependencies, "get_eh_client_manager", lambda: cloud)
    doomed, keeper = await pair(world)
    rejected, _ = await pair(world, pages=[b"not in the keeper"])
    await _favorite(world, doomed)
    await _favorite(world, rejected)
    results = await run(world, (rejected, keeper), (doomed, keeper), remove_favorite=True)
    assert outcome(results) == [("rejected", "not_contained"), ("deleted", None)]
    assert cloud.removed == [doomed.gid]
    assert not await _is_favorite(world, doomed)
    assert await _is_favorite(world, rejected)


@pytest.mark.parametrize("how", ["refused", "raises"])
async def test_failed_cloud_removal_leaves_everything(world, monkeypatch, how) -> None:
    class Failing(_Cloud):
        async def remove_favorites(self, gids):
            if how == "raises":
                raise RuntimeError("cloud is down")
            return list(gids)

    monkeypatch.setattr(dependencies, "get_eh_client_manager", Failing)
    doomed, keeper = await pair(world)
    await _favorite(world, doomed)
    assert outcome(await run(world, (doomed, keeper), remove_favorite=True)) == [
        ("failed", "cloud_failed")
    ]
    await assert_kept(world, doomed, keeper)
    assert await _is_favorite(world, doomed)


# --- user data (13.5, assertion 25) ----------------------------------------


@pytest.fixture
async def shelf(world):
    """Lists, series and tags made for one test, removed afterwards."""

    class Shelf:
        def __init__(self) -> None:
            self.lists: list[int] = []
            self.series: list[int] = []
            self.tags: list[int] = []

        async def add(self, row, bucket: list[int] | None = None):
            async with world.factory() as session, session.begin():
                session.add(row)
            if bucket is not None:
                bucket.append(row.id)
            return row

        async def tag(self, gallery, namespace: str, name: str) -> None:
            async with world.factory() as session:
                found = await session.scalar(
                    select(Tag).where(Tag.namespace == namespace, Tag.name == name)
                )
            found = found or await self.add(Tag(namespace=namespace, name=name), self.tags)
            await self.add(GalleryTag(gallery_id=gallery.id, tag_id=found.id))

    made = Shelf()
    made.lists, made.series, made.tags = [], [], []
    yield made
    async with world.factory() as session, session.begin():
        await session.execute(delete(LocalList).where(LocalList.id.in_(made.lists)))
        await session.execute(delete(Series).where(Series.id.in_(made.series)))
        await session.execute(delete(Tag).where(Tag.id.in_(made.tags)))


async def user_data(world, gallery) -> dict:
    async with world.factory() as session:
        row = await session.get(Gallery, gallery.id)
        member = await session.get(SeriesItem, gallery.id)
        progress = await session.get(ReadingProgress, gallery.id)
        lists = await session.scalars(
            select(LocalListItem.list_id).where(LocalListItem.gallery_id == gallery.id)
        )
        tags = await session.execute(
            select(Tag.namespace, Tag.name)
            .join(GalleryTag, GalleryTag.tag_id == Tag.id)
            .where(GalleryTag.gallery_id == gallery.id)
        )
        return {
            "rating": row.local_rating,
            "note": row.local_note,
            "lists": set(lists),
            "tags": {tuple(t) for t in tags},
            "series": (member.series_id, member.source) if member else None,
            "page": progress.current_page if progress else None,
        }


async def test_user_data_moves_to_the_keeper(world, shelf) -> None:
    doomed, keeper = await pair(world, pages=PAGES)
    await change_row(world, doomed, local_rating=4, local_note="from the old one")
    mine = await shelf.add(LocalList(name="made-up list"), shelf.lists)
    both = await shelf.add(LocalList(name="made-up shared"), shelf.lists)
    for list_id, gallery in ((mine.id, doomed), (both.id, doomed), (both.id, keeper)):
        await shelf.add(LocalListItem(list_id=list_id, gallery_id=gallery.id))
    manual = await shelf.add(Series(name="made-up manual"), shelf.series)
    auto = await shelf.add(Series(name="made-up auto", match_key=f"k{doomed.gid}"), shelf.series)
    await shelf.add(SeriesItem(series_id=manual.id, gallery_id=doomed.id, source="manual"))
    await shelf.add(SeriesItem(series_id=auto.id, gallery_id=keeper.id, source="auto"))
    await shelf.tag(doomed, "local", f"mine-{doomed.gid}")
    await shelf.tag(doomed, "local", f"both-{doomed.gid}")
    await shelf.tag(keeper, "local", f"both-{doomed.gid}")
    await shelf.tag(doomed, "artist", f"eh-{doomed.gid}")
    await shelf.add(ReadingProgress(gallery_id=doomed.id, current_page=2, total_pages=3))

    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert await user_data(world, keeper) == {
        "rating": 4,
        "note": "from the old one",
        "lists": {mine.id, both.id},
        "tags": {("local", f"mine-{doomed.gid}"), ("local", f"both-{doomed.gid}")},
        "series": (manual.id, "manual"),
        "page": 2,
    }


async def test_the_keepers_own_data_wins(world, shelf) -> None:
    doomed, keeper = await pair(world)
    await change_row(world, doomed, local_rating=1, local_note="theirs")
    await change_row(world, keeper, local_rating=5, local_note="mine")
    first = await shelf.add(Series(name="made-up first"), shelf.series)
    second = await shelf.add(Series(name="made-up second"), shelf.series)
    await shelf.add(SeriesItem(series_id=first.id, gallery_id=doomed.id, source="manual"))
    await shelf.add(SeriesItem(series_id=second.id, gallery_id=keeper.id, source="manual"))
    await shelf.add(ReadingProgress(gallery_id=doomed.id, current_page=2, total_pages=3))
    await shelf.add(ReadingProgress(gallery_id=keeper.id, current_page=1, total_pages=3))

    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    data = await user_data(world, keeper)
    assert (data["rating"], data["note"], data["page"]) == (5, "mine\ntheirs", 1)
    assert data["series"] == (second.id, "manual")


async def test_auto_series_and_progress_of_a_smaller_copy_stay_behind(world, shelf) -> None:
    doomed, keeper = await pair(world, pages=PAGES[:2])
    auto = await shelf.add(Series(name="made-up", match_key=f"k{doomed.gid}"), shelf.series)
    await shelf.add(SeriesItem(series_id=auto.id, gallery_id=doomed.id, source="auto"))
    await shelf.add(ReadingProgress(gallery_id=doomed.id, current_page=1, total_pages=2))
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    data = await user_data(world, keeper)
    assert data["series"] is None and data["page"] is None


@pytest.mark.parametrize("record", [SeriesItemRemoval, SeriesCloudExclusion])
async def test_the_keeper_does_not_return_to_a_series_it_was_taken_out_of(
    world, shelf, record
) -> None:
    doomed, keeper = await pair(world)
    left = await shelf.add(Series(name="made-up left"), shelf.series)
    await shelf.add(record(series_id=left.id, gid=keeper.gid))
    await shelf.add(SeriesItem(series_id=left.id, gallery_id=doomed.id, source="manual"))

    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert (await user_data(world, keeper))["series"] is None


async def test_a_removal_from_another_series_does_not_stop_the_membership(
    world, shelf
) -> None:
    doomed, keeper = await pair(world)
    left = await shelf.add(Series(name="made-up left"), shelf.series)
    kept = await shelf.add(Series(name="made-up kept"), shelf.series)
    await shelf.add(SeriesItemRemoval(series_id=left.id, gid=keeper.gid))
    await shelf.add(SeriesItem(series_id=kept.id, gallery_id=doomed.id, source="manual"))

    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert (await user_data(world, keeper))["series"] == (kept.id, "manual")


def before_the_files_go(monkeypatch, action) -> None:
    real = local_deletion.delete_galleries_local

    async def act_then_delete(*args, **kwargs):
        await action()
        return await real(*args, **kwargs)

    monkeypatch.setattr(deletion, "delete_galleries_local", act_then_delete)


async def test_a_gallery_moved_after_the_review_is_left_where_it_now_is(
    world, monkeypatch
) -> None:
    doomed, keeper = await pair(world)
    moved = world.write("downloaded-again", PAGES, "cbz")
    before_the_files_go(
        monkeypatch, lambda: change_row(world, doomed, storage_path=str(moved))
    )

    assert outcome(await run(world, (doomed, keeper))) == [("failed", "delete_failed")]
    assert moved.exists() and doomed.path.exists()
    row = await world.row(doomed.id)
    assert (row.storage_path, row.trashed) == (str(moved), False)


@pytest.mark.parametrize("changed", ["doomed", "keeper"])
async def test_files_changed_after_the_last_look_stop_the_delete(
    world, monkeypatch, changed
) -> None:
    doomed = await world.gallery(PAGES, kind="folder")
    keeper = await world.gallery(PAGES, kind="folder")
    target = doomed if changed == "doomed" else keeper

    async def grow() -> None:
        (target.path / "099.jpg").write_bytes(b"never compared")

    before_the_files_go(monkeypatch, grow)

    assert outcome(await run(world, (doomed, keeper))) == [("failed", "delete_failed")]
    await assert_kept(world, doomed, keeper)
    assert (target.path / "099.jpg").exists() and (doomed.path / "001.jpg").exists()


async def test_failed_transfer_keeps_the_doomed_copy_and_moves_nothing(
    world, shelf, monkeypatch
) -> None:
    doomed, keeper = await pair(world)
    await change_row(world, doomed, local_rating=4, local_note="note")
    mine = await shelf.add(LocalList(name="made-up list"), shelf.lists)
    await shelf.add(LocalListItem(list_id=mine.id, gallery_id=doomed.id))

    def broken(*_args, **_kwargs):
        raise RuntimeError("tag statement failed")

    # Fails after the list statement has already run in the same transaction.
    monkeypatch.setattr(deletion.dedup_transfer, "local_tags_transfer_stmt", broken)
    assert outcome(await run(world, (doomed, keeper))) == [("failed", "transfer_failed")]
    await assert_kept(world, doomed, keeper)
    data = await user_data(world, keeper)
    assert (data["rating"], data["note"], data["lists"]) == (None, None, set())


@pytest.fixture
def read_only(world):
    """A library in which nothing can be removed, as after a permission or disk fault."""
    yield world.library.chmod
    world.library.chmod(0o700)


async def test_failed_file_removal_can_be_retried_as_is(world, read_only) -> None:
    doomed, keeper = await pair(world)
    await change_row(world, doomed, local_note="theirs")
    await change_row(world, keeper, local_note="mine")
    read_only(0o500)
    (result,) = await run(world, (doomed, keeper))
    assert outcome([result]) == [("failed", "delete_failed")]
    assert result.detail == {"files": "kept", "failed_paths": [str(doomed.path)]}
    await assert_kept(world, doomed, keeper)

    read_only(0o700)
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    assert (await user_data(world, keeper))["note"] == "mine\ntheirs"


async def test_partial_removal_names_what_is_left(world, monkeypatch) -> None:
    doomed = await world.gallery(PAGES, kind="folder")
    keeper = await world.gallery(PAGES)

    def one_then_fail(path, **_):
        (Path(path) / "001.jpg").unlink()
        raise OSError("disk fault")

    monkeypatch.setattr(local_deletion.shutil, "rmtree", one_then_fail)
    (result,) = await run(world, (doomed, keeper))
    assert outcome([result]) == [("failed", "delete_failed")]
    assert result.detail["files"] == "partial"
    assert result.detail["remaining"] == ["002.jpg", "003.jpg"]
    assert (await world.row(doomed.id)).trashed


@pytest.mark.parametrize("step", ["favorite_sync", "transfer"])
async def test_failures_after_the_cloud_removal_say_what_was_done(
    world, monkeypatch, step
) -> None:
    async def fail(*_args, **_kwargs):
        raise OperationalError("update", {}, Exception("database went away"))

    cloud = _Cloud()
    monkeypatch.setattr(dependencies, "get_eh_client_manager", lambda: cloud)
    if step == "transfer":
        monkeypatch.setattr(deletion.dedup_transfer, "transfer_to_keeper", fail)
    else:
        monkeypatch.setattr(FavoritesRepository, "remove_gids", fail)
    doomed, keeper = await pair(world)
    await _favorite(world, doomed)
    (result,) = await run(world, (doomed, keeper), remove_favorite=True)
    reason = "transfer_failed" if step == "transfer" else "favorite_sync_failed"
    assert outcome([result]) == [("failed", reason)]
    assert result.detail == {"cloud_removed": True, "favorite_synced": step == "transfer"}
    assert cloud.removed == [doomed.gid]
    await assert_kept(world, doomed, keeper)


async def test_progress_stays_behind_when_the_page_order_differs(world) -> None:
    doomed, keeper = await pair(world, keeper_pages=list(reversed(PAGES)))
    async with world.factory() as session, session.begin():
        session.add(ReadingProgress(gallery_id=doomed.id, current_page=1, total_pages=3))
    assert outcome(await run(world, (doomed, keeper))) == [("deleted", None)]
    async with world.factory() as session:
        assert await session.get(ReadingProgress, keeper.id) is None


@pytest.mark.parametrize(
    ("where", "blocks"),
    [("gone", False), ("unmounted", True), ("outside", True)],
)
async def test_a_copy_that_is_confirmed_gone_no_longer_blocks(
    world, tmp_path, where, blocks
) -> None:
    doomed, keeper = await pair(world)
    (world.library / "mount-point").mkdir()
    second = {
        "gone": world.library / "removed.cbz",
        # An unmounted disk leaves an empty mount point and reports "not found" too.
        "unmounted": world.library / "mount-point" / "shelf" / "copy.cbz",
        "outside": tmp_path / "not-a-root" / "copy.cbz",
    }[where]
    async with recorded_copy(world, doomed, second):
        expected = ("rejected", "has_copies") if blocks else ("deleted", None)
        assert outcome(await run(world, (doomed, keeper))) == [expected]


# --- the route ---------------------------------------------------------------


async def _post(body: dict) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/api/library/duplicates/delete", json=body)


async def test_route_reports_each_item(world) -> None:
    keeper = await world.gallery(PAGES)
    good, bad = await world.gallery(PAGES), await world.gallery([b"elsewhere"])
    response = await _post(
        {"items": [{"gid": g.gid, "keeper_gid": keeper.gid} for g in (good, bad)]}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "results": [
            {"gid": good.gid, "keeper_gid": keeper.gid, "status": "deleted", "reason": None},
            {
                "gid": bad.gid,
                "keeper_gid": keeper.gid,
                "status": "rejected",
                "reason": "not_contained",
                "detail": {"missing_pages": 1},
            },
        ],
        "deleted": 1,
        "rejected": 1,
        "failed": 0,
    }


async def test_route_refusals(world, short_wait) -> None:
    doomed, keeper = await pair(world)
    item = {"gid": doomed.gid, "keeper_gid": keeper.gid}
    response = await _post({"items": [item, item]})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_request"
    assert (await _post({"items": []})).json()["detail"]["code"] == "invalid_request"
    async with held_elsewhere():
        response = await _post({"items": [item]})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "delete_busy"
    await assert_kept(world, doomed, keeper)
