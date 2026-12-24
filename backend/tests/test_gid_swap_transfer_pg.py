import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select
from test_series_plan import (
    add_galleries,
    call,
    favourite,
    members,
    snapshot,
    throwaway_database,
)

from galleryvault.app.routers.series import (
    SeriesCloudItemsRequest,
    delete_series,
    list_series_tombstones,
    remove_series_cloud_items,
)
from galleryvault.app.state import app_state
from galleryvault.db.models import (
    DuplicateDecision,
    DuplicateGroup,
    Gallery,
    GalleryUpdate,
    LocalList,
    LocalListItem,
    OnlineReadingProgress,
    ReadingHistory,
    ReadingProgress,
    Series,
    SeriesExclusion,
    SeriesItem,
)
from galleryvault.db.repositories.series import SeriesRepository
from galleryvault.db.repository import GalleryRepository
from galleryvault.services.maintain import updates_finalize
from galleryvault.services.series import rebuild_series_groups
from galleryvault.services.updates_worker import finalize_gallery_update

OLD_PAGE = 7
OLD_TOTAL = 10
NEW_TOTAL = 5
OLD_LAST_READ = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)


def _gallery(gid: int, *, page_count: int, token: str, title: str) -> Gallery:
    return Gallery(
        gid=gid,
        token=token,
        title=title,
        storage_type="folder",
        storage_path="",
        path_hash=f"t31-{uuid.uuid4().hex}",
        storage_signature="sig",
        page_count=page_count,
        expunged=False,
        trashed=False,
    )


@pytest.mark.asyncio
async def test_finalize_transfers_user_data_to_new_gid(monkeypatch):
    async with throwaway_database() as (_, factory):
        old_gid = 8_400_000 + uuid.uuid4().int % 100_000
        new_gid = old_gid + 200_000

        monkeypatch.setattr(updates_finalize, "record_gallery_update_log", lambda *a, **k: None)

        monkeypatch.setattr(app_state, "session_factory", factory)
        async with factory() as session, session.begin():
            old_gallery = _gallery(
                old_gid, page_count=OLD_TOTAL, token="oldtok", title="Old"
            )
            new_gallery = _gallery(
                new_gid, page_count=NEW_TOTAL, token="newtok", title="New"
            )
            session.add_all([old_gallery, new_gallery])
            await session.flush()
            old_id, new_id = old_gallery.id, new_gallery.id

            update_row = GalleryUpdate(
                gallery_id=old_id,
                old_gid=old_gid,
                new_gid=new_gid,
                new_token="newtok",
                title="Old",
                favcat=1,
                status="downloading",
                confirmed_at=OLD_LAST_READ,
            )
            session.add(update_row)

            session.add(
                ReadingProgress(
                    gallery_id=old_id, current_page=OLD_PAGE, total_pages=OLD_TOTAL
                )
            )
            session.add(
                ReadingHistory(
                    gallery_id=old_id,
                    current_page=OLD_PAGE,
                    total_pages=OLD_TOTAL,
                    last_read_at=OLD_LAST_READ,
                )
            )
            local_list = LocalList(name=f"t31 {uuid.uuid4().hex[:8]}")
            session.add(local_list)
            await session.flush()
            list_id = local_list.id
            session.add(LocalListItem(list_id=list_id, gallery_id=old_id))

            old_series = Series(
                name=f"t31 old {uuid.uuid4().hex[:8]}",
                match_key=f"t31-old-{uuid.uuid4().hex}",
            )
            auto_series = Series(
                name=f"t31 auto {uuid.uuid4().hex[:8]}",
                match_key=f"t31-auto-{uuid.uuid4().hex}",
            )
            session.add_all([old_series, auto_series])
            await session.flush()
            session.add(SeriesItem(series_id=old_series.id, gallery_id=old_id, source="manual"))
            session.add(SeriesItem(series_id=auto_series.id, gallery_id=new_id, source="auto"))
            session.add(SeriesExclusion(gallery_id=old_id))

            session.add(
                OnlineReadingProgress(
                    gid=old_gid,
                    token="oldtok",
                    title="Old online",
                    thumb="oldthumb",
                    current_page=OLD_PAGE,
                    total_pages=OLD_TOTAL,
                    updated_at=OLD_LAST_READ,
                )
            )
            await session.flush()
            update_id = update_row.id

        reason = await finalize_gallery_update(
            SimpleNamespace(id=update_id, gallery_id=old_id, new_gid=new_gid)
        )
        assert reason is None

        async with factory() as session:
            assert await session.get(Gallery, old_id) is None
            assert await session.get(Gallery, new_id) is not None
            assert await session.get(GalleryUpdate, update_id) is None

            assert await session.get(ReadingProgress, old_id) is None
            progress = await session.get(ReadingProgress, new_id)
            assert (progress.current_page, progress.total_pages) == (
                NEW_TOTAL - 1,
                NEW_TOTAL,
            )

            history = await session.scalar(
                select(ReadingHistory).where(ReadingHistory.gallery_id == new_id)
            )
            assert history is not None
            assert (history.current_page, history.total_pages) == (
                NEW_TOTAL - 1,
                NEW_TOTAL,
            )
            assert history.last_read_at == OLD_LAST_READ

            memberships = (
                await session.scalars(
                    select(LocalListItem).where(LocalListItem.gallery_id == new_id)
                )
            ).all()
            assert [m.list_id for m in memberships] == [list_id]

            series_item = await session.get(SeriesItem, new_id)
            assert series_item is not None
            assert series_item.series_id == old_series.id, "manual assignment must win"
            assert series_item.source == "manual"

            assert await session.get(SeriesExclusion, new_id) is not None

            merged = await session.get(OnlineReadingProgress, new_gid)
            assert merged is not None
            assert (merged.current_page, merged.total_pages) == (
                NEW_TOTAL - 1,
                NEW_TOTAL,
            )
            assert merged.token == "newtok", "the new version's metadata wins"
            assert merged.title == "New"
            assert merged.thumb == "oldthumb"
            assert await session.get(OnlineReadingProgress, old_gid) is None


@pytest.mark.asyncio
async def test_a_removal_follows_the_new_gid() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        async with factory() as session, session.begin():
            await SeriesRepository(session).remove_items(series_id, [g[3]])

        new = (await add_galleries(factory, {4: "[Alpha] Quiet Harbor 3"}))[4]
        async with factory() as session, session.begin():
            moved = await GalleryRepository(session).transfer_user_data(
                g[3], new, 1003, 1004
            )
            await session.execute(delete(Gallery).where(Gallery.id == g[3]))
        assert moved["series_item_removals"] == 1
        await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}


async def _new_version(factory, old_id: int, old_gid: int, new_id: int, new_gid: int):
    async with factory() as session, session.begin():
        moved = await GalleryRepository(session).transfer_user_data(
            old_id, new_id, old_gid, new_gid
        )
        await session.execute(delete(Gallery).where(Gallery.id == old_id))
    return moved


@pytest.mark.asyncio
async def test_a_deleted_series_stays_deleted_after_new_versions() -> None:
    async with throwaway_database() as (_, factory):
        titles = {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        g = await add_galleries(factory, titles)
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        assert (await call(factory, delete_series, series_id))["tombstoned"] is True

        new = await add_galleries(factory, {3: titles[1], 4: titles[2]})
        for old, newer in ((1, 3), (2, 4)):
            moved = await _new_version(
                factory, g[old], 1000 + old, new[newer], 1000 + newer
            )
            assert moved["series_tombstones"] == 1
        await rebuild_series_groups(factory)

        assert await snapshot(factory) == {}
        [stone] = await call(factory, list_series_tombstones)
        assert sorted(stone["member_gids"]) == [1001, 1002, 1003, 1004]


@pytest.mark.asyncio
async def test_duplicate_decisions_follow_the_new_gid() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Unrelated Work {n}" for n in (1, 3)}
        )
        before = {
            (900, 1001): ("same", "migrated"),
            (1001, 1005): ("distinct", "user"),
            (1001, 1007): ("distinct", "user"),
            (1001, 1003): ("distinct", "user"),
            (1003, 1007): ("same", "user"),
        }
        async with factory() as session, session.begin():
            session.add_all(
                DuplicateDecision(gid_a=a, gid_b=b, verdict=verdict, source=source)
                for (a, b), (verdict, source) in before.items()
            )

        moved = await _new_version(factory, g[1], 1001, g[3], 1003)

        assert moved["duplicate_decisions"] == 1
        async with factory() as session:
            after = {
                (d.gid_a, d.gid_b): (d.verdict, d.source)
                for d in await session.scalars(select(DuplicateDecision))
            }
        assert after == before | {
            (900, 1003): ("same", "migrated"),
            (1003, 1005): ("distinct", "user"),
        }


@pytest.mark.asyncio
async def test_a_dismissal_not_imported_yet_follows_the_new_gid() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Unrelated Work {n}" for n in (1, 3)}
        )
        async with factory() as session, session.begin():
            session.add_all(
                DuplicateGroup(
                    kind="cross_gid", group_key=key, status="dismissed", member_gids=members
                )
                for key, members in (("with", [1001, 1005]), ("without", [2001, 2002]))
            )

        moved = await _new_version(factory, g[1], 1001, g[3], 1003)

        assert moved["duplicate_decisions"] == 1
        async with factory() as session:
            after = {
                (d.gid_a, d.gid_b): (d.verdict, d.source)
                for d in await session.scalars(select(DuplicateDecision))
            }
        assert after == {
            (1001, 1005): ("distinct", "migrated"),
            (1003, 1005): ("distinct", "migrated"),
        }


@pytest.mark.asyncio
async def test_a_cloud_removal_follows_the_new_gid() -> None:
    async with throwaway_database() as (_, factory):
        titles = {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        g = await add_galleries(factory, titles)
        await favourite(factory, 2001)
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        await call(
            factory,
            remove_series_cloud_items,
            series_id,
            SeriesCloudItemsRequest(gids=[2001]),
        )

        downloaded = (await add_galleries(factory, {3: "[Alpha] Quiet Harbor 3"}))[3]
        async with factory() as session, session.begin():
            (await session.get(Gallery, downloaded)).gid = 2001
        newer = (await add_galleries(factory, {4: "[Alpha] Quiet Harbor 3"}))[4]
        moved = await _new_version(factory, downloaded, 2001, newer, 1004)
        assert moved["series_item_removals"] == 1
        await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == set(
            g.values()
        )
