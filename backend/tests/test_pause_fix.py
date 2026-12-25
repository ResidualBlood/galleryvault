import pytest

from galleryvault.app.state import app_state
from galleryvault.config import get_settings
from galleryvault.db.models import Gallery
from galleryvault.services.settings_service import update_runtime_settings


@pytest.mark.asyncio
async def test_pause_save_merges_not_overwrites(monkeypatch):
    from galleryvault.app.routers import tasks as tasks_module

    base = get_settings()
    base = base.model_copy(update={
        "exhentai_cookies": {"ipb_member_id": "1", "ipb_pass_hash": "h", "igneous": "i"},
        "library_roots": ["/library"],
        "global_paused": False,
    })
    app_state.settings = base

    stored = {"exhentai_cookies": {"ipb_member_id": "1"}, "library_roots": ["/library"], "some_other": "keep"}

    class FakeRepo:
        def __init__(self, session):
            pass
        async def get(self):
            return dict(stored)
        async def save(self, value):
            stored.clear()
            stored.update(value)
            self.saved = value

    monkeypatch.setattr(tasks_module, "SettingsRepository", FakeRepo)
    class FakeSession:
        def begin(self):
            return self
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(tasks_module, "get_session", fake_get_session)
    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: FakeSession()
    update_runtime_settings({"global_paused": True})
    assert app_state.settings.global_paused is True

    result = await tasks_module.set_pause({"paused": True})
    assert result["paused"] is True
    assert stored.get("exhentai_cookies") == {"ipb_member_id": "1"}
    assert stored.get("library_roots") == ["/library"]
    assert stored.get("some_other") == "keep"
    assert stored.get("global_paused") is True
    assert app_state.settings.global_paused is True
    app_state.session_factory = orig_factory


def test_update_runtime_settings_allows_global_paused():
    from galleryvault.services.settings_service import update_runtime_settings

    base = get_settings().model_copy(update={"global_paused": False})
    app_state.settings = base
    update_runtime_settings({"global_paused": True})
    assert app_state.settings.global_paused is True
    update_runtime_settings({"global_paused": False})
    assert app_state.settings.global_paused is False


@pytest.mark.asyncio
async def test_telegram_pause_real_db_merge(monkeypatch):
    from galleryvault.config import Settings
    from galleryvault.services.telegram_bot import TelegramBotService

    stored = {"exhentai_cookies": {"ipb_member_id": "x", "ipb_pass_hash": "y"}, "library_roots": ["/library"], "keep": 1, "global_paused": False}
    saved = {}

    class FakeRepo:
        def __init__(self, session):
            pass
        async def get(self):
            return dict(stored)
        async def save(self, value):
            saved.clear()
            saved.update(value)
            stored.clear()
            stored.update(value)

    monkeypatch.setattr("galleryvault.db.repository.SettingsRepository", FakeRepo)

    class FakeSession:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        def begin(self):
            return self

    class FakeFactory:
        def __call__(self):
            return FakeSession()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    orig_factory = app_state.session_factory
    orig_settings = app_state.settings
    try:
        app_state.session_factory = FakeFactory()  # type: ignore

        base = Settings(telegram_bot_token="tok", telegram_allowed_user_ids=[7], telegram_chat_ids=["7"], telegram_notify_lang="en")
        app_state.settings = base

        class FakeNotifier:
            def __init__(self):
                self.messages = []
            async def send_message(self, text, chat_id=None, force=False):
                self.messages.append((text, chat_id, force))

        class FakeQueue:
            def __init__(self):
                self.items = []
            async def enqueue(self, item):
                self.items.append(item)

        notifier = FakeNotifier()
        queue = FakeQueue()
        bot_settings = Settings(telegram_bot_token="tok", telegram_allowed_user_ids=[7], telegram_chat_ids=["7"], telegram_notify_lang="en")
        bot = TelegramBotService(bot_settings, client=None, queue=queue, notifier=notifier)

        await bot.handle_update({"message": {"from": {"id": 7}, "text": "/pause", "chat": {"id": 7}}})
        assert stored.get("global_paused") is True
        assert stored.get("exhentai_cookies") == {"ipb_member_id": "x", "ipb_pass_hash": "y"}
        assert stored.get("library_roots") == ["/library"]
        assert stored.get("keep") == 1
        assert saved.get("global_paused") is True
        assert app_state.settings.global_paused is True
        assert any("paused" in m[0].lower() or "暂停" in m[0] for m in notifier.messages)

        notifier.messages.clear()
        queue.items.clear()
        await bot.handle_update({"message": {"from": {"id": 7}, "text": "https://exhentai.org/g/12345/abcdef/", "chat": {"id": 7}}})
        assert queue.items == [], "URL should be ignored while paused"
        assert notifier.messages == [], "should not send queued while paused"

        notifier.messages.clear()
        await bot.handle_update({"message": {"from": {"id": 7}, "text": "/resume", "chat": {"id": 7}}})
        assert stored.get("global_paused") is False
        assert app_state.settings.global_paused is False

        await bot.handle_update({"message": {"from": {"id": 7}, "text": "https://exhentai.org/g/12345/abcdef/", "chat": {"id": 7}}})
        assert len(queue.items) == 1
        assert queue.items[0].gid == 12345
    finally:
        app_state.session_factory = orig_factory
        app_state.settings = orig_settings


@pytest.mark.asyncio
async def test_purge_uses_delete_galleries_local_with_delete_files(monkeypatch, tmp_path):
    from galleryvault.app.routers import galleries as gal_mod

    called = {}

    async def fake_delete(galleries, *args, delete_files=False, delete_all_copies=False, trash=None, **kw):
        actual = args[0] if args else galleries
        called["delete_files"] = delete_files
        called["trash"] = trash
        called["count"] = len(actual)
        return [{"gallery_id": g if isinstance(g, int) else g.id, "db_removed": True, "trashed": False, "failed_paths": [], "deleted_paths": []} for g in actual]

    monkeypatch.setattr(gal_mod, "delete_galleries_local", fake_delete)

    g1 = Gallery(id=1, gid=101, title="t1", storage_path=str(tmp_path / "a"), path_hash="h1")
    g2 = Gallery(id=2, gid=102, title="t2", storage_path=str(tmp_path / "b"), path_hash="h2")

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows
        def all(self):
            return self._rows

    class FakeSession:
        async def scalars(self, stmt):
            return FakeResult([g1, g2])
        def begin(self):
            return self
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(gal_mod, "get_session", fake_get_session)
    from galleryvault.app.schemas import BulkDeleteRequest

    result = await gal_mod.purge_galleries(BulkDeleteRequest(ids=[1, 2], delete_files=True))
    assert called["delete_files"] is True
    assert called["trash"] is False
    assert result["purged"] == 2

    await gal_mod.purge_galleries(BulkDeleteRequest(ids=[1], delete_files=False))
    assert called["delete_files"] is False
    assert called["trash"] is False


@pytest.mark.asyncio
async def test_delete_bulk_soft_delete_counts_trashed(monkeypatch):
    from galleryvault.app.routers import galleries as gal_mod
    from galleryvault.app.schemas import BulkDeleteRequest

    g = Gallery(id=10, gid=110, title="t", storage_path="/tmp/a", path_hash="h")

    class FakeResult:
        def all(self):
            return [g]
        def __iter__(self):
            return iter([g])

    class FakeSession:
        async def scalars(self, stmt):
            return FakeResult()
        def begin(self):
            return self
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(gal_mod, "get_session", fake_get_session)

    async def fake_delete(galleries, *args, **kw):
        actual = args[0] if args else galleries
        return [{"gallery_id": g if isinstance(g, int) else g.id, "gid": getattr(g, "gid", None), "db_removed": False, "trashed": True, "failed_paths": [], "deleted_paths": []} for g in actual]

    monkeypatch.setattr(gal_mod, "delete_galleries_local", fake_delete)

    res = await gal_mod.delete_galleries_bulk(BulkDeleteRequest(ids=[10], delete_files=False))
    assert res["deleted"] == 1
    assert res["trashed"] == 1

    async def fake_delete2(galleries, *args, **kw):
        actual = args[0] if args else galleries
        return [{"gallery_id": g if isinstance(g, int) else g.id, "gid": getattr(g, "gid", None), "db_removed": True, "trashed": False, "failed_paths": [], "deleted_paths": []} for g in actual]
    monkeypatch.setattr(gal_mod, "delete_galleries_local", fake_delete2)
    res2 = await gal_mod.delete_galleries_bulk(BulkDeleteRequest(ids=[10], delete_files=True))
    assert res2["deleted"] == 1


@pytest.mark.asyncio
async def test_scan_returns_paused_not_423(monkeypatch):
    from galleryvault.app.routers import tasks as tasks_mod

    base = get_settings().model_copy(update={"global_paused": True})
    app_state.settings = base
    result = await tasks_mod.trigger_scan()
    assert result["status"] == "paused"
    base2 = get_settings().model_copy(update={"global_paused": False})
    app_state.settings = base2
    class FakeTM:
        def __init__(self):
            self.scan_state = {"running": False}
        def clear_cancelled(self, *a): pass
    monkeypatch.setattr(tasks_mod, "get_task_manager", lambda: FakeTM())
    def fake_spawn(coro, name):
        import contextlib

        with contextlib.suppress(Exception):
            coro.close()
    monkeypatch.setattr(tasks_mod, "spawn_task", fake_spawn)
    result2 = await tasks_mod.trigger_scan()
    assert result2["status"] in ("running", "started", "paused")


@pytest.mark.asyncio
async def test_integrity_excludes_none_and_max_pages(monkeypatch):
    import inspect

    from galleryvault.db.repositories.galleries import GalleryRepository
    src = inspect.getsource(GalleryRepository.list_integrity_issues)
    assert "Gallery.page_count.is_(None)" not in src or "is_not(None)" in src
    assert "file_count" not in src
    assert "max_pages" not in src
    assert "DownloadTask" not in src
    assert "trashed.is_(False)" in src


@pytest.mark.asyncio
async def test_integrity_detects_corrupt_magic_and_count_mismatch(tmp_path, monkeypatch):
    import inspect

    from galleryvault.app.routers.galleries import list_integrity
    from galleryvault.db.models import Gallery
    from galleryvault.db.repositories.galleries import GalleryRepository
    from galleryvault.services.integrity_worker import gallery_has_bad_page_magic
    from galleryvault.services.tasks import TaskManager

    dir_corrupt = tmp_path / "corrupt_gallery"
    dir_corrupt.mkdir()
    (dir_corrupt / "00000001.webp").write_bytes(b"\x00" * 32)
    (dir_corrupt / "00000002.webp").write_bytes(b"\xff\xd8\xff" + b"\x00" * 20)
    g1 = Gallery(id=1, gid=1001, title="corrupt_magic", page_count=2, storage_path=str(dir_corrupt), trashed=False, expunged=False)

    dir_mismatch = tmp_path / "mismatch_gallery"
    dir_mismatch.mkdir()
    g2 = Gallery(id=2, gid=1002, title="count_mismatch", page_count=5, storage_path=str(dir_mismatch), trashed=False, expunged=False)

    dir_valid = tmp_path / "valid_gallery"
    dir_valid.mkdir()
    (dir_valid / "00000001.webp").write_bytes(b"RIFF" + b"\x00" * 20)
    (dir_valid / "00000002.webp").write_bytes(b"\x89PNG" + b"\x00" * 20)
    g3 = Gallery(id=3, gid=1003, title="valid_complete", page_count=2, storage_path=str(dir_valid), trashed=False, expunged=False)

    repo_src = inspect.getsource(GalleryRepository.list_integrity_issues)
    assert "glob" not in repo_src
    assert "open(" not in repo_src

    assert gallery_has_bad_page_magic(str(dir_corrupt), 2) is True
    assert gallery_has_bad_page_magic(str(dir_valid), 2) is False

    class _ScalarResult:
        def __init__(self, rows):
            self._rows = list(rows)

        def all(self):
            return self._rows

    class FakeSession:
        async def scalars(self, stmt):
            s = str(stmt).lower()
            if "!=" in s or "<>" in s:
                return _ScalarResult([g2])
            if ".id in" in s or " id in" in s:
                return _ScalarResult([g1])
            return _ScalarResult([g1, g3])

        async def execute(self, stmt):
            return []

    fake_session = FakeSession()

    async def fake_get_session():
        yield fake_session

    monkeypatch.setattr("galleryvault.app.routers.galleries.get_session", fake_get_session)

    repo = GalleryRepository(fake_session)

    total_no_extra, rows_no_extra = await repo.list_integrity_issues(1, 10)
    assert total_no_extra == 1
    assert [r.id for r in rows_no_extra] == [2]

    total_with_extra, rows_with_extra = await repo.list_integrity_issues(1, 10, extra_ids=[1])
    assert total_with_extra == 2
    row_ids = [r.id for r in rows_with_extra]
    assert 1 in row_ids
    assert 2 in row_ids
    assert 3 not in row_ids

    from galleryvault.app.routers.galleries import trigger_integrity_scan

    tm = TaskManager()
    monkeypatch.setattr("galleryvault.app.routers.galleries.get_task_manager", lambda: tm)

    spawned = []

    def fake_spawn(coro, name):
        import contextlib

        spawned.append(name)
        with contextlib.suppress(Exception):
            coro.close()

    monkeypatch.setattr("galleryvault.app.routers.galleries.spawn_task", fake_spawn)

    result1 = await list_integrity(1, 10)
    assert "magic_scan" in result1
    assert result1["magic_scan"]["running"] is False
    assert result1["magic_scan"]["corrupt"] == 0
    assert len(spawned) == 0
    assert result1["total"] == 1
    assert [item["id"] for item in result1["items"]] == [2]

    scan_res1 = await trigger_integrity_scan()
    assert scan_res1["running"] is True
    assert len(spawned) == 1
    assert spawned[0] == "integrity magic scan"

    scan_res2 = await trigger_integrity_scan()
    assert scan_res2["running"] is True
    assert len(spawned) == 1

    tm.integrity_state["running"] = False
    monkeypatch.setattr(
        "galleryvault.app.routers.galleries.get_current_settings",
        lambda: type("Settings", (), {"global_paused": True})(),
    )
    paused_res = await trigger_integrity_scan()
    assert paused_res.get("status") == "paused"
    assert len(spawned) == 1

    tm.integrity_state["running"] = True
    tm.integrity_state["scanned"] = 42
    tm.integrity_state["total"] = 100
    tm.integrity_state["started_at"] = "2026-09-05T00:00:00Z"
    summary = tm.get_running_summary()
    integrity_tasks = [t for t in summary if t.get("task") == "integrity"]
    assert len(integrity_tasks) == 1
    assert integrity_tasks[0]["done"] == 42
    assert integrity_tasks[0]["total"] == 100
    assert integrity_tasks[0]["started_at"] == "2026-09-05T00:00:00Z"

    tm.integrity_state["corrupt_ids"] = [1]
    result2 = await list_integrity(1, 10)
    assert len(spawned) == 1
    assert result2["magic_scan"]["corrupt"] == 1
    assert result2["total"] == 2
    item_ids = [item["id"] for item in result2["items"]]
    assert 1 in item_ids
    assert 2 in item_ids


def test_parse_image_limits_html_fixtures():
    from galleryvault.services.eh_client import EhClient

    client = EhClient(get_settings())
    old_html = '<div class="homebox"><p>You are currently at <strong>538</strong> towards a limit of <strong>50,000</strong>.</p></div>'
    assert client._parse_image_limits(old_html) == {"current": 538, "limit": 50000}
    new_html = '<p>You are currently at <strong>1,234</strong> towards your account limit of <strong>5,000</strong>.</p>'
    assert client._parse_image_limits(new_html) == {"current": 1234, "limit": 5000}
    plain = 'You are currently at 99 towards a limit of 1000'
    assert client._parse_image_limits(plain) == {"current": 99, "limit": 1000}
    mixed = 'YOU ARE CURRENTLY AT <b>2,500</b> TOWARDS A LIMIT OF <b>25,000</b>'
    assert client._parse_image_limits(mixed) == {"current": 2500, "limit": 25000}
    simple = '<div>Image Limit: 123 / 5000</div>'
    assert client._parse_image_limits(simple) == {"current": 123, "limit": 5000}
    assert client._parse_image_limits('<html>Sad Panda</html>') is None
    assert client._parse_image_limits('<html>No limits here</html>') is None
    ip_quota = '<p>Your IP is currently not restricted</p>'
    assert client._parse_image_limits(ip_quota) is None


@pytest.mark.asyncio
async def test_fetch_image_limits_uses_home_php_and_fallback(monkeypatch):
    from galleryvault.services.eh_client import EhClient

    call_paths = []

    async def fake_get(self, url, **kwargs):
        call_paths.append(url)

        class Resp:
            pass

        r = Resp()
        r.text = '<p>You are currently at <strong>10</strong> towards a limit of <strong>100</strong>.</p>' if url == "/home.php" else '<html>no</html>'
        r.url = url
        return r

    monkeypatch.setattr(EhClient, "_get", fake_get)
    client = EhClient(get_settings())
    result = await client.fetch_image_limits()
    assert result == {"current": 10, "limit": 100}
    assert call_paths[0] == "/home.php"
    call_paths.clear()
    async def fake_get2(self, url, **kwargs):
        call_paths.append(url)

        class Resp:
            pass

        r = Resp()
        r.text = '<html>no</html>' if url == "/home.php" else '<p>You are currently at 5 towards a limit of 50</p>'
        r.url = url
        return r
    monkeypatch.setattr(EhClient, "_get", fake_get2)
    result2 = await client.fetch_image_limits()
    assert result2 == {"current": 5, "limit": 50}
    assert call_paths == ["/home.php", "/"]


@pytest.mark.asyncio
async def test_quota_includes_image_limits(monkeypatch):
    from galleryvault.services import quota as quota_mod

    app_state.extra["gp_cache"] = {}
    class FakeClient:
        async def fetch_gp_balance(self):
            return 12345
        async def fetch_image_limits(self):
            return {"current": 800, "limit": 5000}

    app_state.eh_client = FakeClient()
    app_state.settings = get_settings()
    quota_mod._GP_LOCK = None
    result = await quota_mod.get_quota()
    assert result["gp"] == 12345
    assert result["image_limit"] == {"current": 800, "limit": 5000}
    assert result["image_limits"] == {"current": 800, "limit": 5000}
    result2 = await quota_mod.get_quota()
    assert result2["cached"] is True
    app_state.eh_client = None
    app_state.extra.pop("gp_cache", None)


@pytest.mark.asyncio
async def test_quota_image_limit_failure_uses_short_ttl(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from galleryvault.services import quota as quota_mod

    il_calls: list[int] = []
    gp_calls: list[int] = []

    class FakeClient:
        async def fetch_gp_balance(self):
            gp_calls.append(1)
            return 99

        async def fetch_image_limits(self):
            il_calls.append(1)
            raise RuntimeError("il down")

    app_state.extra["gp_cache"] = {}
    app_state.eh_client = FakeClient()
    app_state.settings = get_settings()
    quota_mod._GP_LOCK = None
    try:
        result = await quota_mod.get_quota()
        assert result["gp"] == 99
        assert result["image_limit"] is None
        assert result["cached"] is False
        assert len(il_calls) == 1
        assert len(gp_calls) == 1

        result2 = await quota_mod.get_quota()
        assert result2["cached"] is True
        assert result2["gp"] == 99
        assert result2["image_limit"] is None
        assert len(il_calls) == 1
        assert len(gp_calls) == 1

        cache = app_state.extra["gp_cache"]
        cache["il_checked_at"] = (datetime.now(UTC) - timedelta(seconds=61)).isoformat()
        result3 = await quota_mod.get_quota()
        assert result3["gp"] == 99
        assert len(il_calls) == 2
        assert len(gp_calls) == 1
    finally:
        app_state.eh_client = None
        app_state.extra.pop("gp_cache", None)


@pytest.mark.asyncio
async def test_quota_image_limit_none_uses_short_ttl(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from galleryvault.services import quota as quota_mod

    il_calls: list[int] = []
    gp_calls: list[int] = []

    class FakeClient:
        async def fetch_gp_balance(self):
            gp_calls.append(1)
            return 99

        async def fetch_image_limits(self):
            il_calls.append(1)

    app_state.extra["gp_cache"] = {}
    app_state.eh_client = FakeClient()
    app_state.settings = get_settings()
    quota_mod._GP_LOCK = None
    try:
        result = await quota_mod.get_quota()
        assert result["gp"] == 99
        assert result["image_limit"] is None
        assert result["cached"] is False
        assert app_state.extra["gp_cache"]["il_error"] is True
        assert len(il_calls) == 1
        assert len(gp_calls) == 1

        result2 = await quota_mod.get_quota()
        assert result2["cached"] is True
        assert result2["image_limit"] is None
        assert len(il_calls) == 1
        assert len(gp_calls) == 1

        cache = app_state.extra["gp_cache"]
        cache["il_checked_at"] = (datetime.now(UTC) - timedelta(seconds=61)).isoformat()
        result3 = await quota_mod.get_quota()
        assert result3["gp"] == 99
        assert len(il_calls) == 2
        assert len(gp_calls) == 1
        assert app_state.extra["gp_cache"]["il_error"] is True
    finally:
        app_state.eh_client = None
        app_state.extra.pop("gp_cache", None)
