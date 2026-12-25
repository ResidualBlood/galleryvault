import asyncio
import json
import logging
import os
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError
from test_dedup_fingerprints import PAGES, Library
from test_dedup_links import ADVERT_LOOKS, Book, by_pair, in_memory, pages, shelf
from test_dedup_links import Library as Shelves
from test_series_plan import throwaway_database

import galleryvault
from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateGroup,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    GalleryTag,
    Tag,
    TaskRun,
)
from galleryvault.db.repositories.dedup_links import CLOUD_SIG_KEY, DedupLinkRepository
from galleryvault.logging import configure_logging, get_recent_logs
from galleryvault.services.dedup import fingerprints as fp
from galleryvault.services.dedup import links, views, worker


@pytest.fixture
async def library(tmp_path):
    async with throwaway_database() as (engine, factory):
        library = Library(factory, tmp_path)
        library.url = engine.url.render_as_string(hide_password=False)
        yield library


VOLATILE = ("updated_at", "looks_checked_at", "revision", "links_revision")


class Clock:
    def __init__(self) -> None:
        self.now = 10_000.0

    def __call__(self) -> float:
        return self.now


def make_worker(library, clock=None, **kwargs) -> worker.Worker:
    return worker.Worker(
        library.factory, thumbs_root=library.thumbs, clock=clock or Clock(), **kwargs
    )


async def settle(library, subject=None) -> worker.Worker:
    subject = subject or make_worker(library)
    await asyncio.sleep(0.02)
    for _ in range(20):
        if not await subject.run_round():
            return subject
    raise AssertionError("the worker never settled")


def make_shelf_worker(shelves, clock=None) -> worker.Worker:
    return worker.Worker(shelves.factory, thumbs_root=Path("/nonexistent"), clock=clock or Clock())


def cloud_favorite() -> FavoriteItem:
    return FavoriteItem(
        gid=5000, favcat=0, token="0" * 10, title="Invented Alpha Story", url="u"
    )


async def two_books(library) -> tuple[int, int]:
    return (
        await library.add(1001, PAGES[:6], title="Invented Alpha Story"),
        await library.add(1002, PAGES[:9], title="Invented Beta Story"),
    )


async def link_rows(library) -> list[tuple]:
    columns = [c for c in DuplicateLink.__table__.c if c.name != "computed_at"]
    async with library.factory() as session:
        query = select(*columns).order_by(DuplicateLink.gid_a, DuplicateLink.gid_b)
        return [tuple(row) for row in await session.execute(query)]


async def fingerprint_rows(library, *skip: str) -> list[tuple]:
    columns = [c for c in GalleryFingerprint.__table__.c if c.name not in skip]
    async with library.factory() as session:
        query = select(*columns).order_by(GalleryFingerprint.gallery_id)
        return [tuple(row) for row in await session.execute(query)]


async def runs(library) -> list[TaskRun]:
    async with library.factory() as session:
        query = select(TaskRun).where(TaskRun.name == worker.TASK_NAME).order_by(TaskRun.id)
        return list(await session.scalars(query))


class Calls:
    def __init__(self, monkeypatch) -> None:
        self.count: dict[str, int] = {}
        for name in (
            "refresh_fingerprints",
            "recompute_pending",
            "recompute_cloud",
            "fill_folder_checksums",
        ):
            self.count[name] = 0
            monkeypatch.setattr(worker, name, self._counted(name, getattr(worker, name)))

    def _counted(self, name, real):
        async def run(*args, **kwargs):
            self.count[name] += 1
            return await real(*args, **kwargs)

        return run


async def test_a_round_fingerprints_relates_and_records_the_run(library) -> None:
    await two_books(library)
    folder = await library.add(
        1003, PAGES[10:14], storage_type="folder", title="Invented Gamma Story"
    )

    await settle(library)

    assert (await library.row(folder)).keys_exact
    assert [(a, b) for a, b, *_ in await link_rows(library)] == [(1001, 1002)]
    async with library.factory() as session:
        query = select(func.count()).where(
            GalleryFingerprint.links_revision.is_distinct_from(GalleryFingerprint.revision)
        )
        assert await session.scalar(query) == 0
    latest = (await runs(library))[-1]
    assert (latest.status, latest.done, latest.total) == ("success", 3, 3)


async def test_a_computed_library_is_left_alone(library, monkeypatch) -> None:
    await two_books(library)
    subject = await settle(library)
    recorded = len(await runs(library))
    calls = Calls(monkeypatch)

    for _ in range(5):
        assert not await subject.run_round()

    assert calls.count == dict.fromkeys(calls.count, 0)
    assert len(await runs(library)) == recorded


async def _retitle(library, gallery):
    async with library.factory() as session, session.begin():
        await session.execute(
            update(Gallery).where(Gallery.id == gallery).values(title="Invented Delta Story")
        )


async def _tag(library, gallery):
    async with library.factory() as session, session.begin():
        tag = Tag(namespace="artist", name="made up painter")
        session.add(tag)
        await session.flush()
        session.add(GalleryTag(gallery_id=gallery, tag_id=tag.id))


async def _favorite(library, gallery):
    async with library.factory() as session, session.begin():
        session.add(
            FavoriteItem(gid=1001, favcat=0, token="0" * 10, title="Invented Alpha Story", url="u")
        )


async def _parent(library, gallery):
    async with library.factory() as session, session.begin():
        session.add(GalleryMetadata(gid=1001, token="0" * 10, title="x", parent_gid=999))


async def _rescan(library, gallery):
    await library.replace(gallery, PAGES[20:26])


async def _new_gallery(library, gallery):
    await library.add(1009, PAGES[30:35])


@pytest.mark.parametrize(
    "change", [_retitle, _tag, _favorite, _parent, _rescan, _new_gallery]
)
async def test_a_change_in_the_database_is_picked_up_at_once(
    library, monkeypatch, change
) -> None:
    first, _ = await two_books(library)
    subject = await settle(library)
    calls = Calls(monkeypatch)

    await change(library, first)
    await settle(library, subject)

    assert calls.count["refresh_fingerprints"] == 1
    reference = await fingerprint_rows(library, *VOLATILE)
    stored = await link_rows(library)
    async with library.factory() as session, session.begin():
        for model in (GalleryFingerprint, DuplicateLink):
            await session.execute(delete(model))
        await session.execute(delete(AppConfig).where(AppConfig.key == CLOUD_SIG_KEY))
    await settle(library)
    assert reference == await fingerprint_rows(
        library, *VOLATILE
    )
    assert stored == await link_rows(library)


async def test_new_thumbnails_wait_for_the_full_check(library, monkeypatch) -> None:
    gallery = await library.add(1011, PAGES[:4], thumbs=False)
    clock = Clock()
    subject = await settle(library, make_worker(library, clock))
    calls = Calls(monkeypatch)
    for index, label in enumerate(PAGES[:4]):
        library.thumb(gallery, index, label)

    clock.now += worker.DEDUP_WORKER_FULL_CHECK_SECONDS - 1
    assert not await subject.run_round()
    assert calls.count["refresh_fingerprints"] == 0

    clock.now += 1
    await settle(library, subject)
    assert calls.count["refresh_fingerprints"] == 1
    assert (await library.row(gallery)).looks_count == 4


async def test_what_cannot_be_computed_is_retried_with_growing_delays(
    library, monkeypatch
) -> None:
    bad, _ = await two_books(library)
    real = fp._refresh_one
    broken = True

    async def refresh_one(factory, gallery_id, **kwargs):
        if broken and gallery_id == bad:
            raise RuntimeError("made-up failure")
        return await real(factory, gallery_id, **kwargs)

    monkeypatch.setattr(fp, "_refresh_one", refresh_one)
    calls = Calls(monkeypatch)
    clock = Clock()
    subject = make_worker(library, clock)
    await settle(library, subject)

    assert (await runs(library))[-1].status == "failed"
    assert "1 fingerprints" in (await runs(library))[-1].reason
    tried = calls.count["refresh_fingerprints"]
    poll = worker.DEDUP_WORKER_POLL_SECONDS
    for delay in (poll, poll * 2, poll * 4):
        clock.now += delay - 1
        assert not await subject.run_round()
        assert calls.count["refresh_fingerprints"] == tried
        clock.now += 1
        assert not await subject.run_round()
        tried += 1
        assert calls.count["refresh_fingerprints"] == tried

    broken = False
    clock.now += poll * 8
    await settle(library, subject)
    assert await library.row(bad) is not None
    assert (await runs(library))[-1].status == "success"


async def test_a_cloud_item_that_cannot_be_related_does_not_spin(library, monkeypatch) -> None:
    await two_books(library)
    async with library.factory() as session, session.begin():
        session.add(cloud_favorite())
    real = links._relate_all

    def relate_all(own, others, *args):
        if own.gid == 5000:
            raise RuntimeError("made-up failure")
        return real(own, others, *args)

    monkeypatch.setattr(links, "_relate_all", relate_all)
    calls = Calls(monkeypatch)
    subject = await settle(library)

    before = calls.count["recompute_cloud"]
    for _ in range(5):
        assert not await subject.run_round()
    assert calls.count["recompute_cloud"] == before


async def test_old_dismissals_are_imported_every_round(library) -> None:
    await two_books(library)
    subject = await settle(library)
    async with library.factory() as session, session.begin():
        session.add(
            DuplicateGroup(
                group_key="made-up",
                kind="cross_gid",
                status="dismissed",
                member_gids=[1001, 1002],
            )
        )

    for _ in range(2):
        await subject.run_round()

    async with library.factory() as session:
        rows = (await session.scalars(select(DuplicateDecision))).all()
        group = await session.scalar(select(DuplicateGroup))
    assert [(r.gid_a, r.gid_b, r.verdict, r.source) for r in rows] == [
        (1001, 1002, "distinct", "migrated")
    ]
    assert group.status == "dismissed"


async def test_a_kill_between_relations_and_the_cloud_step_is_made_up(library) -> None:
    await two_books(library)
    async with library.factory() as session, session.begin():
        session.add(cloud_favorite())
    await settle(library)
    reference = await link_rows(library)
    assert any(5000 in row[:2] for row in reference)

    async with library.factory() as session, session.begin():
        await session.execute(delete(DuplicateLink))
        await links.mark_all_stale(session)
    await links.recompute_pending(library.factory)
    await settle(library)

    assert await link_rows(library) == reference


async def test_reading_the_groups_computes_nothing(library) -> None:
    await two_books(library)
    await settle(library)
    async with library.factory() as session, session.begin():
        await links.mark_all_stale(session)
    before = await link_rows(library), await fingerprint_rows(library)

    async with library.factory() as session:
        for scope in ("library", "favorites"):
            await views.load_groups(session, scope=scope, status="open")

    assert (await link_rows(library), await fingerprint_rows(library)) == before


async def test_every_gallery_of_every_stage_is_followed_by_the_hook(library, monkeypatch) -> None:
    await two_books(library)
    await library.add(1003, PAGES[10:14], storage_type="folder", title="Invented Gamma Story")
    seen: dict[str, int] = {}
    real_done = fp.gallery_done
    subject = make_worker(library)
    real_after = subject._after_gallery

    async def after(seconds):
        seen[subject._stage] = seen.get(subject._stage, 0) + 1
        await real_after(seconds)

    monkeypatch.setattr(subject, "_after_gallery", after)
    await subject.run_round()

    assert real_done is fp.gallery_done
    assert seen == {"fingerprints": 3, "links": 3, "folders": 1}


async def test_the_worker_stops_between_galleries_when_told(library) -> None:
    await two_books(library)

    def gone() -> None:
        if done:
            raise SystemExit(0)
        done.append(True)

    done: list[bool] = []
    with pytest.raises(SystemExit):
        await make_worker(library, check_alive=gone).run_round()
    async with library.factory() as session:
        assert await session.scalar(select(func.count()).select_from(GalleryFingerprint)) == 1


SLOW_WORKER = """
import asyncio
from galleryvault.services.dedup import fingerprints, worker

real = fingerprints._refresh_one

async def slow(*args, **kwargs):
    await asyncio.sleep(0.2)
    return await real(*args, **kwargs)

fingerprints._refresh_one = slow
worker.main([])
"""


async def spawn(library, script: str) -> asyncio.subprocess.Process:
    env = {
        **os.environ,
        "DATABASE_URL": library.url,
        "THUMBNAIL_CACHE_DIR": str(library.thumbs),
        "PYTHONPATH": str(Path(galleryvault.__file__).parents[1]),
    }
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def until(condition, timeout: float = 90) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not await condition():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.05)


async def test_a_killed_worker_goes_on_where_it_stopped(library) -> None:
    for number in range(12):
        await library.add(
            1100 + number,
            PAGES[number : number + 5],
            title=f"Invented Series Volume {number}",
        )

    async def count() -> int:
        async with library.factory() as session:
            return await session.scalar(select(func.count()).select_from(GalleryFingerprint))

    async def some() -> bool:
        return await count() >= 3

    async def finished() -> bool:
        latest = await runs(library)
        return bool(latest) and latest[-1].status == "success"

    first = await spawn(library, SLOW_WORKER)
    try:
        await until(some)
    finally:
        first.send_signal(signal.SIGKILL)
        await first.wait()
    done_before = await count()
    assert done_before < 12
    before = await fingerprint_rows(library, "links_revision")

    second = await spawn(library, "from galleryvault.services.dedup import worker\n" + FAST)
    try:
        await until(finished, timeout=180)
    finally:
        second.kill()
        await second.wait()

    assert (await fingerprint_rows(library, "links_revision"))[:done_before] == before
    resumed = await fingerprint_rows(library, *VOLATILE)
    stored = await link_rows(library)
    async with library.factory() as session, session.begin():
        for model in (GalleryFingerprint, DuplicateLink):
            await session.execute(delete(model))
    await settle(library)
    assert resumed == await fingerprint_rows(
        library, *VOLATILE
    )
    assert stored == await link_rows(library)


FAST = "worker.main([])\n"


CUT_THE_LOCK = text(
    "select pg_terminate_backend(pid, 5000) from pg_locks where locktype = 'advisory' "
    "and database = (select oid from pg_database where datname = current_database())"
)


async def test_losing_the_lock_connection_stops_the_writes(library) -> None:
    for number in range(12):
        await library.add(1200 + number, PAGES[number : number + 3])

    async def count() -> int:
        async with library.factory() as session:
            return await session.scalar(select(func.count()).select_from(GalleryFingerprint))

    async def some() -> bool:
        return await count() >= 2

    process = await spawn(library, SLOW_WORKER)
    try:
        await until(some)
        async with library.factory() as session:
            assert (await session.execute(CUT_THE_LOCK)).scalars().all() == [True]
        at_cut = await count()
        assert await asyncio.wait_for(process.wait(), 60) == 1
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    commits_already_past_the_check = 1
    assert await count() <= at_cut + commits_already_past_the_check < 12


async def test_a_second_worker_on_the_same_database_gives_up(library) -> None:
    await two_books(library)
    first = await spawn(library, "from galleryvault.services.dedup import worker\n" + FAST)

    async def started() -> bool:
        return bool(await runs(library))

    try:
        await until(started)
        second = await spawn(library, "from galleryvault.services.dedup import worker\n" + FAST)
        assert await asyncio.wait_for(second.wait(), 60) == 3
    finally:
        first.kill()
        await first.wait()


@pytest.fixture
def state():
    worker.worker_state.__init__()
    yield worker.worker_state
    worker.worker_state.__init__()


def python(script: str) -> list[str]:
    return [sys.executable, "-c", script]


async def stop(task: asyncio.Task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_restarts_wait_one_two_four_minutes_and_at_most_an_hour() -> None:
    assert [worker.restart_delay(n) for n in (1, 2, 3, 7, 60)] == [60, 120, 240, 3600, 3600]


async def test_a_disabled_worker_starts_nothing_and_touches_nothing(
    state, monkeypatch
) -> None:
    async def refuse(*args, **kwargs):
        raise AssertionError("started while disabled")

    monkeypatch.setattr(worker._Process, "spawn", refuse)

    def no_session():
        raise AssertionError("opened a session while disabled")

    task = asyncio.create_task(worker.supervise(lambda: False, no_session, tick=0.01))
    await asyncio.sleep(0.1)
    assert not task.done()
    await stop(task)
    assert not state.alive and state.failures == 0


async def test_a_crash_is_recorded_and_not_restarted_at_once(library, state) -> None:
    started = library.root / "started"
    script = (
        f"open({str(started)!r}, 'a').write('x')\n"
        "print('made-up traceback line')\n"
        "raise SystemExit(7)"
    )
    task = asyncio.create_task(
        worker.supervise(lambda: True, library.factory, command=python(script), tick=0.02)
    )

    async def recorded() -> bool:
        return bool(await runs(library))

    await until(recorded)
    await asyncio.sleep(0.2)
    await stop(task)

    assert started.read_text() == "x"
    assert state.failures == 1
    assert "made-up traceback line (exit code 7)" == state.last_error
    assert state.retry_at - datetime.now(UTC) > timedelta(seconds=50)
    (run,) = await runs(library)
    assert (run.status, run.last_error) == ("failed", state.last_error)


async def test_crashes_in_a_row_are_counted(library, state, monkeypatch) -> None:
    monkeypatch.setattr(worker, "DEDUP_WORKER_RESTART_SECONDS", 0)
    task = asyncio.create_task(
        worker.supervise(
            lambda: True, library.factory, command=python("raise SystemExit(1)"), tick=0.02
        )
    )

    async def several() -> bool:
        return state.failures >= 3

    await until(several)
    await stop(task)


async def test_switching_off_stops_the_process_and_closes_its_run(library, state) -> None:
    pid_file = library.root / "pid"
    script = (
        "import os, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(300)"
    )
    on = [True]
    task = asyncio.create_task(
        worker.supervise(lambda: on[0], library.factory, command=python(script), tick=0.02)
    )

    async def running() -> bool:
        return pid_file.exists() and bool(pid_file.read_text()) and state.alive

    await until(running)
    async with library.factory() as session, session.begin():
        session.add(TaskRun(name=worker.TASK_NAME, run_id="made-up"))
    on[0] = False

    async def cancelled() -> bool:
        return (await runs(library))[-1].status == "cancelled"

    await until(cancelled)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert not state.alive
    await stop(task)


async def test_shutting_the_backend_down_stops_the_process(library, state) -> None:
    pid_file = library.root / "pid"
    script = (
        "import os, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(300)"
    )
    task = asyncio.create_task(
        worker.supervise(lambda: True, library.factory, command=python(script), tick=0.02)
    )

    async def running() -> bool:
        return pid_file.exists() and bool(pid_file.read_text())

    await until(running)
    await stop(task)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_the_process_logs_are_logged_by_the_backend(library, state, caplog) -> None:
    line = json.dumps(
        {
            "time": "2000-01-01T00:00:00+00:00",
            "level": "ERROR",
            "logger": "galleryvault.services.dedup.made_up",
            "message": "Made-up failure",
            "gallery_id": 7,
            "exception": "Traceback...\nValueError: broken",
        }
    )
    task = asyncio.create_task(
        worker.supervise(
            lambda: True,
            library.factory,
            command=python(f"print({line!r}); raise SystemExit(1)"),
            tick=0.02,
        )
    )

    async def failed() -> bool:
        return state.failures >= 1

    with caplog.at_level(logging.INFO):
        await until(failed)
    await stop(task)

    (record,) = [r for r in caplog.records if r.getMessage() == "Made-up failure"]
    assert record.name == "galleryvault.services.dedup.made_up"
    assert record.context["gallery_id"] == 7
    assert state.last_error == "Made-up failure: ValueError: broken (exit code 1)"


PROXY_PASSWORD = "fakeProxyPass42"
PROXY_URL = f"socks5://someone:{PROXY_PASSWORD}@127.0.0.1:1080"
COOKIE_VALUE = "0123456789abcdef0123456789abcdef"
LEAKS = (PROXY_PASSWORD, COOKIE_VALUE)

_LOGGED_BY_THE_WORKER = f"""
import logging
from galleryvault.logging import configure_logging, log_extra
configure_logging("INFO", as_json=True)
try:
    raise RuntimeError("proxy {PROXY_URL} refused")
except RuntimeError:
    logging.getLogger("galleryvault.services.dedup.made_up").exception(
        "Made-up failure ipb_pass_hash={COOKIE_VALUE}", extra=log_extra(proxy="{PROXY_URL}")
    )
raise SystemExit(1)
"""
_JSON_LINE_PAST_THE_LOGGING = json.dumps(
    {
        "level": "ERROR",
        "logger": "galleryvault.services.dedup.made_up",
        "message": f"Made-up failure ipb_pass_hash={COOKIE_VALUE}",
        "proxy": PROXY_URL,
        "exception": f"Traceback...\nRuntimeError: proxy {PROXY_URL} refused",
    }
)
_INTERPRETER_ERROR_LINE = f"RuntimeError: proxy {PROXY_URL} refused ipb_pass_hash={COOKIE_VALUE}"


@pytest.mark.parametrize(
    ("script", "masked_by_the_worker"),
    [
        (_LOGGED_BY_THE_WORKER, True),
        (f"print({_JSON_LINE_PAST_THE_LOGGING!r}); raise SystemExit(1)", False),
        (f"import sys; sys.stderr.write({_INTERPRETER_ERROR_LINE!r} + chr(10)); raise SystemExit(1)", False),
    ],
    ids=["logged", "raw-json", "raw-text"],
)
async def test_credentials_in_the_process_output_reach_no_log_state_or_row(
    library, state, restore_logging, capsys, tmp_path, monkeypatch, script, masked_by_the_worker
) -> None:
    log_file = tmp_path / "app.log"
    configure_logging("INFO", log_file=log_file)
    received: list[str] = []
    forward = worker._forward

    def recorded(line: str) -> str | None:
        received.append(line)
        return forward(line)

    monkeypatch.setattr(worker, "_forward", recorded)
    task = asyncio.create_task(
        worker.supervise(lambda: True, library.factory, command=python(script), tick=0.02)
    )

    async def recorded_run() -> bool:
        return bool(await runs(library))

    await until(recorded_run)
    await stop(task)

    assert received and state.failures == 1
    if masked_by_the_worker:
        assert not [leak for leak in LEAKS if leak in "\n".join(received)]
    async with library.factory() as session:
        stored = await session.scalar(
            text("select last_error || ' ' || reason from task_runs where name = :name"),
            {"name": worker.TASK_NAME},
        )
    sinks = {
        "status page": state.last_error,
        "task run row": stored,
        "stdout": capsys.readouterr().out,
        "log file": log_file.read_text(encoding="utf-8"),
        "recent logs": json.dumps(get_recent_logs(min_level="DEBUG", limit=500), default=str),
    }
    assert "refused" in state.last_error and "refused" in stored
    assert "Made-up failure" in sinks["log file"] or "refused" in sinks["log file"]
    assert not [(name, leak) for name, value in sinks.items() for leak in LEAKS if leak in value]


async def test_the_real_command_runs_the_worker(library, state, monkeypatch, caplog) -> None:
    await two_books(library)
    monkeypatch.setenv("DATABASE_URL", library.url)
    monkeypatch.setenv("THUMBNAIL_CACHE_DIR", str(library.thumbs))
    monkeypatch.setenv("PYTHONPATH", str(Path(galleryvault.__file__).parents[1]))
    task = asyncio.create_task(worker.supervise(lambda: True, library.factory, tick=0.05))

    async def finished() -> bool:
        latest = await runs(library)
        return bool(latest) and latest[-1].status == "success"

    with caplog.at_level(logging.INFO):
        await until(finished)
    assert state.alive and state.failures == 0
    await stop(task)
    started = [r for r in caplog.records if r.getMessage() == "Dedup worker started"]
    assert [r.name for r in started] == ["galleryvault.services.dedup.worker"]


@pytest.fixture
async def shelves(monkeypatch):
    async def nothing(*args, **kwargs):
        return 0

    monkeypatch.setattr(worker, "refresh_fingerprints", nothing)
    monkeypatch.setattr(worker, "fill_folder_checksums", nothing)
    async with throwaway_database() as (engine, factory):
        yield Shelves(engine, factory)


class Recount:
    def __init__(self, monkeypatch) -> None:
        self.tried = 0
        self.failure = ""
        original = DedupLinkRepository.look_holders

        async def look_holders(repo, keep):
            self.tried += 1
            if self.failure:
                await repo.session.execute(text("set local statement_timeout = 20"))
                await repo.session.execute(text(self.failure))
            return await original(repo, keep)

        monkeypatch.setattr(DedupLinkRepository, "look_holders", look_holders)


async def test_a_recount_that_times_out_neither_stops_new_relations_nor_leaves_them_wrong(
    shelves, monkeypatch
) -> None:
    recount = Recount(monkeypatch)
    clock = Clock()
    subject = make_shelf_worker(shelves, clock)
    await shelves.fill(books=shelf(3), clouds=())
    await settle(shelves, subject)
    assert await shelves.common() == frozenset()

    recount.failure = "select pg_sleep(2)"
    recount.tried = 0
    await shelves.put(shelf(4)[3])
    await settle(shelves, subject)

    assert recount.tried == 1
    assert await shelves.pending() == []
    assert by_pair(await shelves.relations())[300, 303] == "partial_look"
    failed = (await runs(shelves))[-1]
    assert failed.status == "failed"
    assert "boilerplate pages not counted" in failed.reason
    assert "statement timeout" in failed.reason
    assert failed.last_error == failed.reason

    await shelves.put(Book(330, pages("shelf0-", 12), authors=("wren",)))
    await settle(shelves, subject)
    assert recount.tried == 1
    assert (300, 330) in by_pair(await shelves.relations())
    assert (await runs(shelves))[-1].status == "failed"

    recorded = len(await runs(shelves))
    clock.now += worker.DEDUP_WORKER_POLL_SECONDS
    await settle(shelves, subject)
    assert recount.tried == 2
    clock.now += worker.DEDUP_WORKER_POLL_SECONDS
    await settle(shelves, subject)
    assert recount.tried == 2
    assert len(await runs(shelves)) == recorded

    recount.failure = ""
    clock.now += worker.DEDUP_WORKER_POLL_SECONDS
    await settle(shelves, subject)

    assert recount.tried == 3
    assert await shelves.common() == ADVERT_LOOKS
    assert await shelves.relations() == in_memory(list(shelves.books.values()))
    assert (300, 303) not in by_pair(await shelves.relations())
    assert (await runs(shelves))[-1].status == "success"


@pytest.mark.parametrize("lost", ["database", "lock"])
async def test_a_recount_still_exits_when_the_database_or_the_lock_is_gone(
    shelves, monkeypatch, lost
) -> None:
    await shelves.fill(books=shelf(3), clouds=())

    async def look_holders(repo, keep):
        if lost == "lock":
            raise worker.LockLost("made-up")
        await repo.session.execute(text("select pg_terminate_backend(pg_backend_pid())"))

    monkeypatch.setattr(DedupLinkRepository, "look_holders", look_holders)

    with pytest.raises(worker.LockLost if lost == "lock" else DBAPIError):
        await make_shelf_worker(shelves).run_round()
    assert len(await shelves.pending()) == 3
