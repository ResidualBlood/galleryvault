"""Progress, switch conditions and the check before switching (spec §7.2, §8.2).

Each test runs in a throwaway database and skips when none is reachable; the
container acceptance requires 0 skipped.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from gallery_dedup import ALGO_VERSION, DENSE_MAX_PAGES, RELATION_RULES
from sqlalchemy import delete, select, text, update
from test_dedup_fingerprints import PAGES, Library
from test_series_plan import throwaway_database

from galleryvault.app.routers import settings as settings_router
from galleryvault.app.schemas import SettingsRequest
from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateGroup,
    DuplicateLink,
    Gallery,
    GalleryFingerprint,
    TaskRun,
)
from galleryvault.db.repositories.dedup_links import COMMON_LOOKS_KEY, DedupLinkRepository
from galleryvault.services.dedup import fingerprints as fp
from galleryvault.services.dedup import status, verify, worker


@pytest.fixture
async def library(tmp_path):
    async with throwaway_database() as (_, factory):
        yield Library(factory, tmp_path)


async def seed(library, count: int = 1, *, start: int = 1, **columns) -> None:
    """Galleries with a finished fingerprint row each, without any file."""
    async with library.factory() as session, session.begin():
        for number in range(start, start + count):
            gallery = Gallery(
                gid=7000 + number,
                title=f"Invented Seeded Book {number}",
                storage_type="cbz",
                storage_path=f"/nowhere/{number}",
                path_hash=f"seeded-{number}",
                storage_signature="sig",
                page_count=10,
                expunged=False,
                trashed=False,
            )
            session.add(gallery)
            await session.flush()
            values = {
                "algo": ALGO_VERSION,
                "source_sig": "sig",
                "meta_sig": "meta",
                "page_count": 10,
                "page_keys": [0] * 10,
                "looks": bytes(320),
                "looks_count": 10,
                "revision": 1,
                "links_revision": 1,
                **columns,
            }
            session.add(GalleryFingerprint(gallery_id=gallery.id, **values))
        await DedupLinkRepository(session).store_common_looks("made-up", ())


async def change_row(library, gid: int, **columns) -> None:
    async with library.factory() as session, session.begin():
        gallery = await session.scalar(select(Gallery.id).where(Gallery.gid == gid))
        await session.execute(
            update(GalleryFingerprint)
            .where(GalleryFingerprint.gallery_id == gallery)
            .values(**columns)
        )


async def checked(library, status_: str = "success", **payload) -> None:
    async with library.factory() as session, session.begin():
        session.add(
            TaskRun(
                name=verify.TASK_NAME,
                run_id=f"made-up-{datetime.now(UTC).timestamp()}",
                status=status_,
                started_at=datetime.now(UTC),
                completed_at=None if status_ == "running" else datetime.now(UTC),
                payload={"links_through": None, **payload},
            )
        )


async def blockers(library, *, worker_enabled: bool = True) -> list[str]:
    async with library.factory() as session:
        return await status.switch_blockers(session, worker_enabled=worker_enabled)


async def report(library) -> dict:
    async with library.factory() as session:
        return await status.engine_status(session, engine="title", worker_enabled=True)


async def add_link(library, **columns) -> None:
    async with library.factory() as session, session.begin():
        session.add(
            DuplicateLink(gid_a=7001, gid_b=7002, tier="review", kind="title", **columns)
        )


@pytest.fixture
async def ready(library):
    """A hundred galleries, computed and checked: nothing forbids switching."""
    await seed(library, 100)
    await checked(library)
    assert await blockers(library) == []
    return library


# -- blockers -------------------------------------------------------------------


async def test_worker_disabled(ready) -> None:
    assert await blockers(ready, worker_enabled=False) == ["worker_disabled"]


async def test_fingerprints_missing(ready) -> None:
    async with ready.factory() as session, session.begin():
        session.add(
            Gallery(
                gid=9999,
                title="Invented Newcomer",
                storage_type="cbz",
                storage_path="/nowhere/new",
                path_hash="new",
                storage_signature="sig",
                page_count=1,
                expunged=False,
                trashed=False,
            )
        )
    assert await blockers(ready) == ["fingerprints_missing"]


@pytest.mark.parametrize("columns", [{"source_sig": "old"}, {"algo": ALGO_VERSION - 1}])
async def test_fingerprints_stale(ready, columns) -> None:
    await change_row(ready, 7001, **columns)
    assert await blockers(ready) == ["fingerprints_stale"]


@pytest.mark.parametrize("columns", [{"links_revision": None}, {"revision": 2}])
async def test_links_stale(ready, columns) -> None:
    await change_row(ready, 7001, **columns)
    assert await blockers(ready) == ["links_stale"]


@pytest.mark.parametrize("left", [None, {"rules": RELATION_RULES - 1, "sig": "", "looks": []}])
async def test_relations_from_other_rules_are_stale(ready, left) -> None:
    async with ready.factory() as session, session.begin():
        await session.execute(delete(AppConfig).where(AppConfig.key == COMMON_LOOKS_KEY))
        if left:
            session.add(AppConfig(key=COMMON_LOOKS_KEY, value=left))

    assert await blockers(ready) == ["links_stale"]
    assert (await start(ready))[0] == "links_stale"


async def test_errors_high_is_more_than_one_in_a_hundred(ready) -> None:
    await change_row(ready, 7001, error="missing")
    # Neither is a sign of broken storage.
    await change_row(ready, 7002, error="no_pages")
    await change_row(ready, 7003, error="unscanned")
    assert await blockers(ready) == []

    await change_row(ready, 7004, error="unreadable")

    assert await blockers(ready) == ["errors_high"]


async def test_look_coverage_under_95_in_a_hundred(ready) -> None:
    for gid in range(7001, 7006):
        await change_row(ready, gid, looks_count=9)
    assert await blockers(ready) == []

    await change_row(ready, 7006, looks_count=9)

    assert await blockers(ready) == ["look_coverage_low"]


async def test_a_gallery_is_look_complete_at_the_package_share_of_its_pages(ready) -> None:
    for gid in range(7001, 7007):
        await change_row(ready, gid, page_count=20, looks_count=19)
    assert await blockers(ready) == []

    for gid in range(7001, 7007):
        await change_row(ready, gid, looks_count=18)

    assert await blockers(ready) == ["look_coverage_low"]


async def computed_before(library) -> None:
    async with library.factory() as session, session.begin():
        session.add(
            TaskRun(
                name=worker.TASK_NAME,
                run_id="made-up-compute",
                status="success",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
            )
        )


async def test_an_old_run_record_over_no_fingerprints_is_not_ready(library) -> None:
    await computed_before(library)

    assert (await report(library))["ready"] is False


async def test_an_old_run_record_over_unrelated_fingerprints_is_not_ready(library) -> None:
    await seed(library, 2, links_revision=None)
    await computed_before(library)

    assert (await report(library))["ready"] is False


async def test_ready_once_computed_on_what_is_stored(library) -> None:
    await seed(library, 2)
    await computed_before(library)

    assert (await report(library))["ready"] is True


async def test_the_report_counts_looks_by_the_same_share_as_the_switch(library) -> None:
    await seed(library, 3)
    await change_row(library, 7001, page_count=20, looks_count=19)
    await change_row(library, 7002, page_count=20, looks_count=18)
    await change_row(library, 7003, page_count=0, looks_count=0)

    assert (await report(library))["progress"]["look_complete"] == 1


async def test_look_coverage_ignores_long_and_unreadable_galleries(ready) -> None:
    for gid in range(7001, 7011):
        await change_row(ready, gid, page_count=DENSE_MAX_PAGES + 1, looks_count=0)
    for gid in range(7011, 7021):
        await change_row(ready, gid, error="no_pages", looks_count=0)

    assert await blockers(ready) == []


async def test_import_pending(ready) -> None:
    async with ready.factory() as session, session.begin():
        session.add(
            DuplicateGroup(
                group_key="made-up",
                kind="cross_gid",
                status="dismissed",
                member_gids=[7001, 7002],
            )
        )
    assert await blockers(ready) == ["import_pending"]


async def test_verify_missing_until_a_check_has_passed(library) -> None:
    await seed(library, 2)
    assert await blockers(library) == ["verify_missing"]
    await checked(library, "running")
    assert await blockers(library) == ["verify_missing"]
    await checked(library, "failed")
    assert await blockers(library) == ["verify_failed"]
    await checked(library)
    assert await blockers(library) == []


async def test_a_relation_computed_after_the_check_asks_for_another(library) -> None:
    await seed(library, 2)
    await checked(library)

    await add_link(library, computed_at=datetime.now(UTC) + timedelta(seconds=5))

    assert await blockers(library) == ["verify_missing"]


async def test_a_relation_written_while_the_check_ran_is_not_covered(library) -> None:
    await seed(library, 2)
    await add_link(library, computed_at=datetime.now(UTC) - timedelta(seconds=5))
    # The check finished later but read the relations before this one existed.
    earlier = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    await checked(library, links_through=earlier)

    assert await blockers(library) == ["verify_missing"]


# -- the status report ----------------------------------------------------------


async def test_the_report_has_the_documented_shape(library) -> None:
    body = await report(library)

    assert set(body) == {
        "engine",
        "saved_engine",
        "fallback_reasons",
        "worker_enabled",
        "ready",
        "blockers",
        "progress",
        "nomination",
        "verify",
        "imported",
        "worker",
    }
    assert set(body["progress"]) == {
        "galleries",
        "fingerprints",
        "fingerprints_stale",
        "links_stale",
        "errors",
        "errors_retrying",
        "look_complete",
        "running",
    }
    assert body["verify"] == {
        "status": "none",
        "completed_at": None,
        "deletable_checked": 0,
        "deletable_failed": 0,
        "dismissed_groups": 0,
        "dismissed_pairs_missing": 0,
        "links": {"deletable": 0, "version": 0, "review": 0},
        "by_kind": {},
    }
    assert body["worker"] == {"alive": False, "failures": 0, "last_error": None, "retry_at": None}
    never_counted = ["links_stale", "verify_missing"]
    assert (body["ready"], body["imported"], body["blockers"]) == (False, True, never_counted)


async def test_the_report_counts_what_is_wrong(library) -> None:
    await seed(library, 6)
    await change_row(library, 7001, source_sig="old")
    await change_row(library, 7002, links_revision=None)
    await change_row(library, 7003, error="missing")
    await change_row(library, 7004, error="no_pages", page_count=0, looks_count=0)
    await change_row(library, 7005, looks_count=3, author_skipped=["busy"])

    body = await report(library)

    assert body["progress"] == {
        "galleries": 6,
        "fingerprints": 6,
        "fingerprints_stale": 1,
        "links_stale": 1,
        "errors": 2,
        "errors_retrying": 1,
        "look_complete": 4,
        "running": False,
    }
    assert body["nomination"]["skipped_galleries"] == 1
    assert body["nomination"]["skipped_authors"] == [{"author": "busy", "galleries": 1}]


async def test_the_numbers_move_as_the_worker_computes(library) -> None:
    await library.add(7101, PAGES[:4])
    await library.add(7102, PAGES[4:8])
    before = await report(library)
    subject = worker.Worker(library.factory, thumbs_root=library.thumbs)
    seen: list[tuple] = []
    real = subject._after_gallery

    async def after(seconds):
        await real(seconds)
        body = await report(library)
        progress = body["progress"]
        seen.append((progress["fingerprints"], progress["links_stale"], progress["running"]))

    subject._after_gallery = after
    await asyncio.sleep(0.02)
    await subject.run_round()

    assert (before["progress"]["fingerprints"], before["ready"]) == (0, False)
    assert seen == [(1, 1, True), (2, 2, True), (2, 1, True), (2, 0, True)]
    body = await report(library)
    assert (body["progress"]["running"], body["ready"]) == (False, True)


async def test_a_skipped_author_is_reported_and_logged(library, monkeypatch, caplog) -> None:
    monkeypatch.setattr(fp, "AUTHOR_BLOCK_LIMIT", 2)
    for number in range(3):
        await library.add(
            7111 + number, PAGES[number * 4 : number * 4 + 4], artists=("busy painter",)
        )
    subject = worker.Worker(library.factory, thumbs_root=library.thumbs)

    with caplog.at_level(logging.WARNING):
        await subject.run_round()

    body = await report(library)
    assert body["nomination"]["skipped_authors"] == [{"author": "busy painter", "galleries": 3}]
    assert any("block limit" in record.getMessage() for record in caplog.records)


# -- the check before switching ---------------------------------------------------


async def computed_pair(library) -> None:
    """7202 holds every page of 7201, so 7201 is deletable."""
    await library.add(7201, PAGES[:6], title="Invented Alpha Story")
    await library.add(7202, PAGES[:9], title="Invented Beta Story")
    await run_worker(library)


async def start(library, **kwargs) -> tuple[str | None, list]:
    spawned: list = []
    kwargs.setdefault("worker_enabled", True)
    refusal = await verify.start_verify(library.factory, spawn=spawned.append, **kwargs)
    return refusal, spawned


async def check(library) -> bool:
    refusal, spawned = await start(library)
    assert refusal is None
    return await spawned[0]


async def test_a_check_reads_every_deletable_pair_again(library) -> None:
    await computed_pair(library)
    assert await blockers(library) == ["verify_missing"]

    assert await check(library)

    summary = (await report(library))["verify"]
    assert summary["status"] == "passed" and summary["completed_at"]
    assert (summary["deletable_checked"], summary["deletable_failed"]) == (1, 0)
    assert summary["links"] == {"deletable": 1, "version": 0, "review": 0}
    assert sum(summary["by_kind"].values()) == 1
    assert await blockers(library) == []


@pytest.mark.parametrize("damage", ["replaced", "removed"])
async def test_a_keeper_that_changed_fails_the_check(library, damage) -> None:
    await computed_pair(library)
    keeper = library.root / "7202.cbz"
    if damage == "removed":
        keeper.unlink()
    else:
        library._write(keeper, PAGES[10:19], "cbz")  # not rescanned

    assert not await check(library)

    summary = (await report(library))["verify"]
    assert (summary["status"], summary["deletable_failed"]) == ("failed", 1)
    assert await blockers(library) == ["verify_failed"]


async def run_worker(library) -> None:
    subject = worker.Worker(library.factory, thumbs_root=library.thumbs)
    await asyncio.sleep(0.02)
    while await subject.run_round():
        pass


async def test_a_check_fails_when_the_files_cannot_be_read(library) -> None:
    await library.add(7201, PAGES[:6], title="Invented Alpha Story")
    await library.add(7202, PAGES[:9], title="Invented Beta Story")
    for gid in (7201, 7202):
        (library.root / f"{gid}.cbz").unlink()
    await run_worker(library)

    assert not await check(library)

    summary = (await report(library))["verify"]
    assert (summary["status"], summary["deletable_checked"]) == ("failed", 0)
    assert "verify_failed" in await blockers(library)


@pytest.mark.parametrize("unreadable, passes", [(1, True), (2, False)])
async def test_a_check_tolerates_only_a_few_unreadable_galleries(
    library, unreadable, passes
) -> None:
    await seed(library, 100)
    for gid in range(7001, 7001 + unreadable):
        await change_row(library, gid, error="unreadable")

    assert await check(library) is passes


async def test_the_check_imports_old_dismissals_first(library) -> None:
    await computed_pair(library)
    async with library.factory() as session, session.begin():
        session.add(
            DuplicateGroup(
                group_key="made-up",
                kind="cross_gid",
                status="dismissed",
                member_gids=[7201, 7202],
            )
        )

    assert await check(library)

    summary = (await report(library))["verify"]
    assert (summary["dismissed_groups"], summary["dismissed_pairs_missing"]) == (1, 0)
    async with library.factory() as session:
        assert (await session.scalars(select(DuplicateDecision))).one().verdict == "distinct"


async def test_a_check_that_breaks_is_recorded_as_failed(library, monkeypatch) -> None:
    await computed_pair(library)

    async def broken(*args, **kwargs):
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(verify, "load_links", broken)

    assert not await check(library)

    async with library.factory() as session:
        run = await session.scalar(select(TaskRun).where(TaskRun.name == verify.TASK_NAME))
    assert (run.status, run.last_error) == ("failed", "made-up failure")


async def test_a_broken_check_stores_no_credentials(library, monkeypatch) -> None:
    await computed_pair(library)
    password = "fakeProxyPass42"

    async def broken(*args, **kwargs):
        raise RuntimeError(f"proxy socks5://someone:{password}@127.0.0.1:1080 refused")

    monkeypatch.setattr(verify, "load_links", broken)

    assert not await check(library)

    async with library.factory() as session:
        stored = await session.scalar(
            text("select last_error || ' ' || reason from task_runs where name = :name"),
            {"name": verify.TASK_NAME},
        )
    assert "refused" in stored and password not in stored


async def test_when_a_check_is_refused(library) -> None:
    await seed(library, 2)
    assert (await start(library, worker_enabled=False))[0] == "worker_disabled"
    await change_row(library, 7001, links_revision=None)
    assert (await start(library))[0] == "links_stale"
    await change_row(library, 7001, links_revision=1)

    first, second = await asyncio.gather(start(library), start(library))

    assert sorted([first[0], second[0]], key=str) == [None, "task_running"]
    for _, spawned in (first, second):
        for coroutine in spawned:
            await coroutine


# -- changing the settings --------------------------------------------------------


@pytest.fixture
def current(monkeypatch):
    """The running settings, restored afterwards; returns a setter."""

    async def nothing():
        return None

    monkeypatch.setattr(settings_router, "refresh_services", nothing)
    monkeypatch.setattr(settings_router, "probe_cookie_health", nothing)

    def use(**values) -> None:
        monkeypatch.setattr(app_state, "settings", Settings(**values))

    use()
    return use


class Dispatcher:
    def spawn(self, coroutine, name):
        coroutine.close()


async def save(library, **values) -> None:
    async with library.factory() as session:
        await settings_router._save_settings(
            SettingsRequest(**values), session=session, dispatcher=Dispatcher()
        )


async def refused(library, **values) -> dict:
    with pytest.raises(HTTPException) as caught:
        await save(library, **values)
    assert caught.value.status_code == 409
    return caught.value.detail


async def test_the_content_engine_is_refused_until_ready(library, current) -> None:
    await seed(library, 2)

    detail = await refused(library, dedup_engine="content")

    assert detail["code"] == "dedup_not_ready" and detail["message"]
    assert detail["blockers"] == ["worker_disabled", "verify_missing"]
    assert app_state.settings.dedup_engine == "title"


async def test_nothing_of_a_refused_save_is_written(library, current) -> None:
    await refused(library, dedup_engine="content", dedup_worker_enabled=True)

    assert app_state.settings.dedup_worker_enabled is False


async def test_the_content_engine_is_switched_on_once_ready(ready, current) -> None:
    # Enabling the worker in the same request counts.
    await save(ready, dedup_engine="content", dedup_worker_enabled=True)

    assert app_state.settings.dedup_engine == "content"


async def test_the_worker_stays_on_under_the_content_engine(library, current) -> None:
    current(dedup_engine="content", dedup_worker_enabled=True)

    detail = await refused(library, dedup_worker_enabled=False)

    assert detail["code"] == "dedup_worker_required"
    # Saving the whole form again asks nothing of an engine already in use.
    await save(library, dedup_engine="content", dedup_worker_enabled=True)


async def test_going_back_to_the_title_engine_has_no_condition(library, current) -> None:
    await seed(library, 2, links_revision=None)
    current(dedup_engine="content", dedup_worker_enabled=True)

    await save(library, dedup_engine="title", dedup_worker_enabled=False)

    assert app_state.settings.dedup_engine == "title"
