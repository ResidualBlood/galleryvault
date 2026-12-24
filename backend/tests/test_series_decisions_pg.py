from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_series_plan import (
    add_galleries,
    add_series,
    call,
    cloud_rows,
    favourite,
    snapshot,
    throwaway_database,
)

from galleryvault.app.dependencies import get_session
from galleryvault.app.routers import series as series_router
from galleryvault.app.routers.series import (
    SeriesCloudItemsRequest,
    SeriesCreateRequest,
    SeriesItemsRequest,
    add_series_cloud_items,
    add_series_items,
    delete_series,
    remove_series_cloud_items,
    remove_series_items,
    rename_series,
)
from galleryvault.db.models import Base, Gallery
from galleryvault.db.repositories.galleries import GalleryRepository
from galleryvault.services.series import rebuild_series_groups

S_TITLES = {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
T_TITLES = {n: f"[Beta] Silver Orchard {n}" for n in (4, 5)}
LONE = 6
CLOUD = 7
RENAMED = "My Harbor"
TITLES = {
    **S_TITLES,
    **T_TITLES,
    LONE: "[Gamma] Lone Book",
    CLOUD: "[Delta] Cloud Book",
}


@dataclass
class Library:
    factory: object
    series: int = 0
    ids: dict[int, int] = field(default_factory=dict)
    gids: dict[int, int] = field(default_factory=dict)
    downloaded_cloud: bool = False
    deleted: bool = False
    renamed: bool = False
    removed: set[int] = field(default_factory=set)
    added: set[int] = field(default_factory=set)
    replaced: set[int] = field(default_factory=set)


async def build(factory) -> Library:
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with factory() as session, session.begin():
        await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    local = {n: title for n, title in TITLES.items() if n != CLOUD}
    library = Library(factory, ids=await add_galleries(factory, local))
    library.gids = {n: 1000 + n for n in TITLES}
    await favourite(factory, library.gids[CLOUD], title=TITLES[CLOUD])
    await rebuild_series_groups(factory)
    library.series = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
    return library


async def rename(lib: Library) -> bool:
    if lib.deleted:
        return False
    body = SeriesCreateRequest(name=RENAMED)
    await call(lib.factory, rename_series, lib.series, body)
    lib.renamed = True
    return True


def removal(label: int):
    async def remove(lib: Library) -> bool:
        member = label in S_TITLES or label in lib.added
        if lib.deleted or label in lib.removed or not member:
            return False
        if label == CLOUD and not lib.downloaded_cloud:
            body = SeriesCloudItemsRequest(gids=[lib.gids[label]])
            await call(lib.factory, remove_series_cloud_items, lib.series, body)
        else:
            body = SeriesItemsRequest(gallery_ids=[lib.ids[label]])
            await call(lib.factory, remove_series_items, lib.series, body)
        lib.removed.add(label)
        lib.added.discard(label)
        return True

    return remove


def addition(label: int):
    async def add(lib: Library) -> bool:
        outside = label in lib.removed or (label not in S_TITLES and label not in lib.added)
        if lib.deleted or not outside:
            return False
        if label == CLOUD and not lib.downloaded_cloud:
            body = SeriesCloudItemsRequest(gids=[lib.gids[label]])
            await call(lib.factory, add_series_cloud_items, lib.series, body)
        else:
            body = SeriesItemsRequest(gallery_ids=[lib.ids[label]])
            await call(lib.factory, add_series_items, lib.series, body)
        lib.added.add(label)
        lib.removed.discard(label)
        return True

    return add


async def delete(lib: Library) -> bool:
    if lib.deleted:
        return False
    await call(lib.factory, delete_series, lib.series)
    lib.deleted = True
    return True


def new_version(label: int):
    async def replace(lib: Library) -> bool:
        if label in lib.replaced or label not in lib.ids:
            return False
        fresh = (await add_galleries(lib.factory, {10 + label: TITLES[label]}))[10 + label]
        old, old_gid, new_gid = lib.ids[label], lib.gids[label], 1010 + label
        async with lib.factory() as session, session.begin():
            await GalleryRepository(session).transfer_user_data(old, fresh, old_gid, new_gid)
            await session.delete(await session.get(Gallery, old))
        lib.ids[label], lib.gids[label] = fresh, new_gid
        lib.replaced.add(label)
        return True

    return replace


async def download(lib: Library) -> bool:
    if lib.downloaded_cloud:
        return False
    lib.ids[CLOUD] = (await add_galleries(lib.factory, {CLOUD: TITLES[CLOUD]}))[CLOUD]
    lib.downloaded_cloud = True
    return True


DECISIONS = {
    "rename": rename,
    "remove": removal(3),
    "add back": addition(3),
    "add": addition(LONE),
    "remove the added": removal(LONE),
    "add cloud": addition(CLOUD),
    "remove cloud": removal(CLOUD),
    "download cloud": download,
    "delete": delete,
    "new version of a member": new_version(1),
    "new version of the removed": new_version(3),
    "new version of the added": new_version(LONE),
}


async def check(lib: Library) -> None:
    state = await snapshot(lib.factory)
    cloud = await cloud_rows(lib.factory)
    series = next((row for row in state.values() if row[0] == lib.series), None)
    everywhere = {gallery for row in state.values() for gallery in row[2]}
    others = {lib.ids[n] for n in T_TITLES}
    assert state["[Beta] Silver Orchard"][2].keys() == others
    if lib.deleted:
        assert series is None
        assert not everywhere & {lib.ids[n] for n in S_TITLES}
        assert lib.gids[CLOUD] not in {gid for _, gid, _ in cloud}
        assert lib.ids.get(CLOUD) not in everywhere
        return
    assert series is not None
    members, in_cloud = series[2], series[3]
    assert not lib.renamed or state[RENAMED][0] == lib.series
    for label in lib.removed:
        assert lib.ids.get(label) not in members
        assert lib.gids[label] not in in_cloud
    for label in lib.added:
        if label in lib.ids:
            assert members.get(lib.ids[label]) == "manual"
        else:
            assert (lib.series, lib.gids[label], "manual") in cloud
    for label in S_TITLES.keys() - lib.removed:
        assert lib.ids[label] in members


@pytest.mark.asyncio
@pytest.mark.parametrize("first", DECISIONS)
async def test_every_pair_of_decisions_survives_a_rebuild(first: str) -> None:
    async with throwaway_database() as (_, factory):
        for second, decide in DECISIONS.items():
            for rebuild_between in (False, True):
                lib = await build(factory)
                if not await DECISIONS[first](lib):
                    continue
                if rebuild_between:
                    await rebuild_series_groups(factory)
                if not await decide(lib):
                    continue
                case = f"{first} -> {second}, rebuild between: {rebuild_between}"
                try:
                    await rebuild_series_groups(factory)
                    await check(lib)
                    settled = await snapshot(factory)
                    await rebuild_series_groups(factory)
                    assert await snapshot(factory) == settled
                except AssertionError as failure:
                    raise AssertionError(case) from failure


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"gids": [1001]}, {"ids": [1]}, {}])
async def test_adding_items_without_gallery_ids_is_refused(body) -> None:
    async with throwaway_database() as (_, factory):
        series_id = await add_series(factory, "Shelf", None, {})
        app = FastAPI()
        app.include_router(series_router.router)

        async def session():
            async with factory() as request_session:
                yield request_session

        app.dependency_overrides[get_session] = session
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            url = f"/api/series/{series_id}/items"
            refused = await http.post(url, json=body)
            empty = await http.post(url, json={"gallery_ids": []})

    assert refused.status_code == 422, refused.text
    assert (empty.status_code, empty.json()["added"]) == (200, 0)
