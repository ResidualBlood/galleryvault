from unittest.mock import AsyncMock

import pytest

from galleryvault.app.dependencies import resolve_display_title
from galleryvault.app.routers import downloads as downloads_router
from galleryvault.db.models import DownloadTask
from galleryvault.db.repositories.downloads import DownloadRepository
from galleryvault.services.eh_client import EhClient


@pytest.mark.asyncio
async def test_download_repository_create_cleans_html_entities_and_prefix():
    added = []

    class FakeSession:
        async def scalar(self, stmt):
            return None

        def add(self, instance):
            added.append(instance)

        async def flush(self):
            pass

    repo = DownloadRepository(FakeSession())
    task = await repo.create(
        gid=3969839,
        token="abcdef1234",
        title="3969839-[Nyako] 2026.4.18 &lt;AI生成&gt; [无修正]",
        title_jpn="3969839-[Nyako] 2026.4.18 &lt;AI生成&gt; [無修正]",
    )
    assert task is not None
    assert task.title == "[Nyako] 2026.4.18 <AI生成> [无修正]"
    assert task.title_jpn == "[Nyako] 2026.4.18 <AI生成> [無修正]"


@pytest.mark.asyncio
async def test_download_repository_create_numeric_fallback():
    added = []

    class FakeSession:
        async def scalar(self, stmt):
            return None

        def add(self, instance):
            added.append(instance)

        async def flush(self):
            pass

    repo = DownloadRepository(FakeSession())
    task = await repo.create(
        gid=12345,
        token="tok",
        title="123456",
        title_jpn="123456-789",
    )
    assert task is not None
    assert task.title == "123456"
    assert task.title_jpn == "123456-789"


def test_resolve_display_title_unescapes_and_strips_prefix():
    # Japanese mode by default
    res = resolve_display_title(
        title="3969839-English &lt;Title&gt;",
        title_jpn="3969839-Japanese &amp; &lt;Title&gt;",
    )
    assert res == "Japanese & <Title>"

    # Fallback to English when jpn empty
    res_en = resolve_display_title(
        title="4119033-NFFA&lt; Ai generated &gt;",
        title_jpn="",
    )
    assert res_en == "NFFA< Ai generated >"


@pytest.mark.asyncio
async def test_eh_client_fetch_gmetadata_unescapes_titles():
    import httpx

    client = EhClient()
    fake_response = httpx.Response(
        200,
        json={
            "gmetadata": [
                {
                    "gid": 4119033,
                    "token": "tok1",
                    "thumb": "https://ehgt.org/t/ab/cd.jpg",
                    "title": "NFFA&lt; Ai generated &gt;",
                    "title_jpn": "&lt;日本語タイトル&gt; &amp; test",
                }
            ]
        },
        request=httpx.Request("POST", "https://api.e-hentai.org/api.php"),
    )
    client._request = AsyncMock(return_value=fake_response)

    res = await client.fetch_gmetadata([(4119033, "tok1")])
    assert 4119033 in res
    assert res[4119033]["title"] == "NFFA< Ai generated >"
    assert res[4119033]["title_jpn"] == "<日本語タイトル> & test"


@pytest.mark.asyncio
async def test_downloads_router_list_downloads_cleans_titles(monkeypatch):
    task = DownloadTask(
        id=6602,
        gid=3969839,
        token="tok",
        title="3969839-[Nyako] 2026.4.18 &lt;AI生成&gt;",
        title_jpn=None,
        status="pending",
        retry_count=0,
        max_retries=10,
    )

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status):
            return 1, [task]

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)
    monkeypatch.setattr(downloads_router.app_state, "downloader", None)

    res = await downloads_router.list_downloads(page=1, page_size=24, status="pending")
    assert len(res["items"]) == 1
    assert res["items"][0]["title"] == "[Nyako] 2026.4.18 <AI生成>"


@pytest.mark.asyncio
async def test_downloads_router_list_exposes_gallery_id_and_cover(monkeypatch):
    rows = [
        {
            "id": 1,
            "gid": 1001,
            "token": "abc12345",
            "title": "Local gallery",
            "status": "success",
            "gallery_id": 42,
        },
        {
            "id": 2,
            "gid": 1002,
            "token": "def67890",
            "title": "Remote only",
            "status": "success",
            "gallery_id": None,
        },
    ]

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status):
            return len(rows), rows

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)
    monkeypatch.setattr(downloads_router.app_state, "downloader", None)

    res = await downloads_router.list_downloads(page=1, page_size=24, status=None)
    local, remote = res["items"]
    assert local["gallery_id"] == 42
    assert local["cover_url"] == "/api/galleries/42/thumb/0"
    assert remote["gallery_id"] is None
    assert remote["cover_url"] == "/api/favorites/cover?gid=1002&token=def67890"


@pytest.mark.asyncio
async def test_download_repository_progress_archive_fallback():
    class FakeRow:
        def __init__(self):
            self.current_page = 0
            self.total_pages = 0
            self.archive_fallback = False
            self.updated_at = None

    fake_row = FakeRow()

    class FakeSession:
        async def get(self, model, task_id):
            return fake_row

        async def flush(self):
            pass

    repo = DownloadRepository(FakeSession())

    # Update progress without archive_fallback -> remains False
    await repo.progress(1, 2, 10)
    assert fake_row.current_page == 2
    assert fake_row.total_pages == 10
    assert fake_row.archive_fallback is False

    # Update progress with archive_fallback=True -> updates to True
    await repo.progress(1, 3, 10, archive_fallback=True)
    assert fake_row.current_page == 3
    assert fake_row.archive_fallback is True

    # Update progress with archive_fallback=None -> keeps True
    await repo.progress(1, 4, 10, archive_fallback=None)
    assert fake_row.current_page == 4
    assert fake_row.archive_fallback is True


@pytest.mark.asyncio
async def test_download_repository_list_page_archive_fallback():
    task = DownloadTask(
        id=1,
        gid=1001,
        token="tok",
        title="Test Title",
        status="downloading",
        quality="resample",
        archive_fallback=True,
    )

    class FakeResult:
        def all(self):
            return [(task, "Test Title", None, 77, 123456)]

    class FakeSession:
        async def scalar(self, stmt):
            return 1

        async def execute(self, stmt):
            return FakeResult()

    repo = DownloadRepository(FakeSession())
    total, items = await repo.list_page(1, 24)
    assert total == 1
    assert len(items) == 1
    assert items[0]["archive_fallback"] is True
    assert items[0].archive_fallback is True
    assert items[0]["gallery_id"] == 77
    assert items[0].gallery_id == 77
    assert items[0]["size_bytes"] == 123456
    assert items[0].size_bytes == 123456


@pytest.mark.asyncio
async def test_download_worker_progress_archive_fallback(monkeypatch):
    from galleryvault.app.state import app_state
    from galleryvault.services.download.notify import download_progress

    progress_calls = []

    class FakeRepo:
        def __init__(self, session):
            pass

        async def progress(self, task_id, current, total, archive_fallback=None):
            progress_calls.append((task_id, current, total, archive_fallback))

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

    monkeypatch.setattr("galleryvault.services.download.notify.DownloadRepository", FakeRepo)
    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: FakeSession()
    try:
        await download_progress(42, 5, 20, archive_fallback=True)
        assert len(progress_calls) == 1
        assert progress_calls[0] == (42, 5, 20, True)
    finally:
        app_state.session_factory = orig_factory


@pytest.mark.asyncio
async def test_download_repository_retry_all():
    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    executed = []
    # 模拟 candidates: (tid, gid, status)
    # gid 1001: tid 2 (failed, 更早), tid 1 (pending, 正在退避) -> 应选 tid 1
    # gid 1002: tid 3 (failed) -> 应选 tid 3
    # gid 1003: tid 4 (cancelled) -> 应选 tid 4
    candidates = [
        (4, 1003, "cancelled"),
        (3, 1002, "failed"),
        (2, 1001, "failed"),
        (1, 1001, "pending"),
    ]

    class FakeSession:
        async def execute(self, stmt):
            executed.append(stmt)
            if len(executed) == 1:
                return FakeResult(candidates)
            return FakeResult([])

    repo = DownloadRepository(FakeSession())
    retried = await repo.retry_all()
    assert retried == [1, 3, 4]
    assert len(executed) == 2

    # 验证 update 语句中字段全部重置为健康初始状态
    update_stmt = executed[1]
    values_by_name = {col.name: getattr(val, "value", val) for col, val in update_stmt._values.items()}
    assert values_by_name["status"] == "pending"
    assert values_by_name["retry_at"] is None
    assert values_by_name["retry_count"] == 0
    assert values_by_name["max_retries"] == 10
    assert values_by_name["error_message"] is None
    assert values_by_name["finished_at"] is None


@pytest.mark.asyncio
async def test_download_repository_retry_all_state_reset():
    from datetime import UTC, datetime, timedelta

    # 包含 pending (带未来 retry_at), failed, cancelled
    tasks = {
        1: DownloadTask(
            id=1,
            gid=101,
            token="tok1",
            status="pending",
            retry_at=datetime.now(UTC) + timedelta(minutes=15),
            retry_count=3,
            max_retries=10,
            error_message="rate limited",
        ),
        2: DownloadTask(
            id=2,
            gid=102,
            token="tok2",
            status="failed",
            retry_at=None,
            retry_count=10,
            max_retries=10,
            error_message="fatal 404",
            finished_at=datetime.now(UTC) - timedelta(hours=1),
        ),
        3: DownloadTask(
            id=3,
            gid=103,
            token="tok3",
            status="cancelled",
            retry_at=None,
            retry_count=1,
            max_retries=10,
            error_message="cancelled",
            finished_at=datetime.now(UTC) - timedelta(hours=2),
        ),
    }

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class FakeSession:
        def __init__(self):
            self.executed = []

        async def execute(self, stmt):
            self.executed.append(stmt)
            if len(self.executed) == 1:
                # SELECT 候选
                return FakeResult([(t.id, t.gid, t.status) for t in tasks.values()])
            # UPDATE 模拟应用到 tasks
            for k, val in stmt._values.items():
                col_name = k.name
                val_raw = getattr(val, "value", val)
                for t in tasks.values():
                    setattr(t, col_name, val_raw)
            return FakeResult([])

    repo = DownloadRepository(FakeSession())
    retried_ids = await repo.retry_all()

    assert retried_ids == [1, 2, 3]
    for t in tasks.values():
        assert t.status == "pending"
        assert t.retry_at is None
        assert t.retry_count == 0
        assert t.max_retries == 10
        assert t.error_message is None
        assert t.finished_at is None


@pytest.mark.asyncio
async def test_download_repository_retry_all_empty():
    class FakeResult:
        def all(self):
            return []

    class FakeSession:
        async def execute(self, stmt):
            return FakeResult()

    repo = DownloadRepository(FakeSession())
    retried = await repo.retry_all()
    assert retried == []


@pytest.mark.asyncio
async def test_downloads_router_retry_all(monkeypatch):
    cancelled_cleared: list[int] = []
    notified: list[bool] = []

    monkeypatch.setattr(
        downloads_router, "clear_download_cancelled", lambda tid: cancelled_cleared.append(tid)
    )
    monkeypatch.setattr(downloads_router, "notify_new_task", lambda: notified.append(True))

    class FakeRepo:
        def __init__(self, session):
            pass

        async def retry_all(self):
            return [101, 102, 103]

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)

    res = await downloads_router.retry_all_downloads()
    assert res["retried_count"] == 3
    assert res["count"] == 3
    assert res["task_ids"] == [101, 102, 103]
    assert cancelled_cleared == [101, 102, 103]
    assert len(notified) == 1


@pytest.mark.asyncio
async def test_downloads_router_retry_all_empty(monkeypatch):
    cancelled_cleared: list[int] = []
    notified: list[bool] = []

    monkeypatch.setattr(
        downloads_router, "clear_download_cancelled", lambda tid: cancelled_cleared.append(tid)
    )
    monkeypatch.setattr(downloads_router, "notify_new_task", lambda: notified.append(True))

    class FakeRepo:
        def __init__(self, session):
            pass

        async def retry_all(self):
            return []

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)

    res = await downloads_router.retry_all_downloads()
    assert res["retried_count"] == 0
    assert res["count"] == 0
    assert res["task_ids"] == []
    assert len(cancelled_cleared) == 0
    assert len(notified) == 0


@pytest.mark.asyncio
async def test_downloads_router_retry_all_scoped_statuses(monkeypatch):
    from fastapi import HTTPException

    from galleryvault.app.schemas import DownloadRetryAllRequest

    seen_statuses: list[list[str] | None] = []
    monkeypatch.setattr(downloads_router, "clear_download_cancelled", lambda tid: None)
    monkeypatch.setattr(downloads_router, "reset_challenge_count", lambda tid: None)
    monkeypatch.setattr(downloads_router, "notify_new_task", lambda: None)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def retry_all(self, statuses=None):
            seen_statuses.append(statuses)
            return [201]

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)

    res = await downloads_router.retry_all_downloads(
        body=DownloadRetryAllRequest(statuses=["failed"])
    )
    assert seen_statuses == [["failed"]]
    assert res["retried_count"] == 1
    assert res["task_ids"] == [201]

    with pytest.raises(HTTPException) as excinfo:
        await downloads_router.retry_all_downloads(
            body=DownloadRetryAllRequest(statuses=["success"])
        )
    assert excinfo.value.status_code == 422


@pytest.mark.asyncio
async def test_downloads_repo_retry_all_respects_statuses_filter():
    executed: list[object] = []

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class FakeSession:
        async def execute(self, stmt):
            executed.append(stmt)
            if len(executed) == 1:
                # Only failed row returned for statuses=["failed"]
                return FakeResult([(51, 5001, "failed", None, None)])
            return FakeResult([])

    repo = DownloadRepository(FakeSession())
    ids = await repo.retry_all(statuses=["failed"])
    assert ids == [51]
    select_sql = str(executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "download_tasks.status IN ('failed')" in select_sql
    assert "'cancelled'" not in select_sql
    assert "('downloading', 'pending')" in select_sql


@pytest.mark.asyncio
async def test_downloads_router_list_includes_counts_finished_at_and_size_bytes(monkeypatch):
    from datetime import UTC, datetime

    finished = datetime(2026, 12, 20, 10, 30, 0, tzinfo=UTC)
    rows = [
        {
            "id": 10,
            "gid": 2001,
            "token": "tok1",
            "title": "Completed gallery",
            "status": "success",
            "gallery_id": 77,
            "finished_at": finished,
            "size_bytes": 12345678,
        }
    ]
    counts = {
        "all": 5,
        "pending": 1,
        "downloading": 1,
        "completed": 1,
        "success": 1,
        "failed": 2,
        "cancelled": 0,
        "ingesting": 0,
        "ingest_failed": 1,
    }

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status):
            return 1, rows

        async def status_counts(self):
            return counts

    async def fake_get_session():
        yield None

    monkeypatch.setattr(downloads_router, "get_session", fake_get_session)
    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)
    monkeypatch.setattr(downloads_router.app_state, "downloader", None)

    res = await downloads_router.list_downloads(page=1, page_size=24, status=None)
    assert res["counts"] == counts
    assert res["items"][0]["finished_at"] == finished
    assert res["items"][0]["size_bytes"] == 12345678



