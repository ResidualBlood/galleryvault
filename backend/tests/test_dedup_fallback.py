import logging
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, update
from test_dedup_decisions import CROSS, api, versions
from test_dedup_status import checked, seed

from galleryvault.app import lifespan
from galleryvault.app.routers import settings as settings_router
from galleryvault.app.schemas import SettingsRequest
from galleryvault.app.state import app_state
from galleryvault.db.models import DuplicateLink, GalleryFingerprint, TaskRun
from galleryvault.db.repositories.settings import SettingsRepository, patch_settings
from galleryvault.services import duplicates as title_engine

__all__ = ["api"]

ENGINE = "/api/library/duplicates/engine"
SAVED = {"dedup_engine": "content", "dedup_worker_enabled": True}


class Dispatcher:
    def spawn(self, coroutine, name):
        coroutine.close()


@pytest.fixture
def quiet_save(monkeypatch):
    async def nothing():
        return None

    monkeypatch.setattr(settings_router, "refresh_services", nothing)
    monkeypatch.setattr(settings_router, "probe_cookie_health", nothing)


async def persist(api, **values) -> None:
    async with api.factory() as session, session.begin():
        await patch_settings(SettingsRepository(session), values)


async def persisted(api) -> dict:
    async with api.factory() as session:
        stored = await SettingsRepository(session).get()
    return {key: stored.get(key) for key in SAVED}


async def save(api, **values) -> None:
    async with api.factory() as session:
        await settings_router._save_settings(
            SettingsRequest(**values), session=session, dispatcher=Dispatcher()
        )


async def start(api) -> None:
    api.use("title", worker=False)
    await lifespan.load_persisted_settings()


def serving() -> str:
    return app_state.settings.active_dedup_engine


async def title_library(api) -> list[list[int]]:
    await api.fill(books=versions(10, 11, 12), clouds=())
    await api.settle()
    await title_engine.scan_library_cross_gid_groups(api.factory)
    return await api.cross()


async def empty_the_dedup_tables(api) -> None:
    async with api.factory() as session, session.begin():
        await session.execute(delete(DuplicateLink))
        await session.execute(delete(GalleryFingerprint))


async def test_empty_tables_are_served_by_the_title_engine(api, caplog) -> None:
    listed = await title_library(api)
    assert listed
    await checked(api)
    await empty_the_dedup_tables(api)
    await persist(api, **SAVED)

    with caplog.at_level(logging.WARNING):
        await start(api)

    assert serving() == "title"
    assert await api.cross() == listed
    assert await persisted(api) == SAVED
    report = await api.get(ENGINE)
    assert (report["engine"], report["saved_engine"]) == ("title", "content")
    assert report["fallback_reasons"] == ["relations_missing"]
    assert any("title" in record.getMessage() for record in caplog.records)


async def test_a_content_engine_never_verified_is_not_served(api) -> None:
    await title_library(api)
    await persist(api, **SAVED)

    await start(api)

    assert serving() == "title"
    assert (await api.get(ENGINE))["fallback_reasons"] == ["never_verified"]


async def test_a_check_that_only_ever_failed_does_not_count(api) -> None:
    await title_library(api)
    await checked(api, "failed")
    await persist(api, **SAVED)

    await start(api)

    assert app_state.settings.dedup_fallback == ("never_verified",)


async def test_stale_relations_and_a_later_failed_check_keep_the_content_engine(api) -> None:
    await title_library(api)
    await checked(api)
    await checked(api, "failed")
    async with api.factory() as session, session.begin():
        await session.execute(
            update(GalleryFingerprint).values(revision=GalleryFingerprint.revision + 1)
        )
    await persist(api, **SAVED)

    await start(api)

    assert serving() == "content"
    report = await api.get(ENGINE)
    assert (report["engine"], report["fallback_reasons"]) == ("content", [])


async def test_a_saved_title_engine_is_not_checked(api) -> None:
    await seed(api, 2, links_revision=None)
    await persist(api, dedup_engine="title")

    await start(api)

    assert app_state.settings.dedup_fallback == ()


async def test_an_empty_library_has_nothing_to_hide(api) -> None:
    await checked(api)
    await persist(api, **SAVED)

    await start(api)

    assert serving() == "content"


async def test_the_title_scan_runs_while_falling_back(api) -> None:
    await api.fill(books=versions(10, 11), clouds=())
    await api.settle()
    await persist(api, **SAVED)
    await start(api)

    await title_engine.scan_library_cross_gid_groups(api.factory)

    assert await api.cross() == [[10, 11]]


async def test_reading_the_settings_keeps_the_fallback(api) -> None:
    await title_library(api)
    await persist(api, **SAVED)
    await start(api)

    async with api.factory() as session:
        stored = await SettingsRepository(session).get()
    settings_router.update_runtime_settings(stored)

    assert serving() == "title"
    assert app_state.settings.dedup_engine == "content"


async def test_the_worker_can_be_toggled_while_falling_back(api, quiet_save) -> None:
    await title_library(api)
    await persist(api, **SAVED)
    await start(api)

    await save(api, dedup_worker_enabled=False)
    await save(api, dedup_worker_enabled=True)

    assert serving() == "title"
    assert await persisted(api) == SAVED


async def test_asking_for_content_again_is_checked_again(api, quiet_save) -> None:
    await title_library(api)
    await persist(api, **SAVED)
    await start(api)

    with pytest.raises(Exception) as refused:
        await save(api, dedup_engine="content")
    assert refused.value.detail["blockers"] == ["verify_missing"]
    assert serving() == "title"

    async with api.factory() as session, session.begin():
        await session.execute(delete(DuplicateLink))
    await checked(api)
    await save(api, dedup_engine="content")

    assert serving() == "content"
    assert app_state.settings.dedup_fallback == ()


async def test_choosing_title_ends_the_fallback(api, quiet_save) -> None:
    await title_library(api)
    await persist(api, **SAVED)
    await start(api)

    await save(api, dedup_engine="title")

    assert app_state.settings.dedup_fallback == ()
    assert (await persisted(api))["dedup_engine"] == "title"
    assert (await api.get(CROSS))["groups"]


async def test_the_list_is_not_ready_on_an_old_run_record(api) -> None:
    await title_library(api)
    async with api.factory() as session, session.begin():
        session.add(
            TaskRun(
                name="dedup-compute",
                run_id="made-up-compute",
                status="success",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
            )
        )
    await empty_the_dedup_tables(api)
    api.use("content")

    assert (await api.get(CROSS))["ready"] is False
