from types import SimpleNamespace

import pytest

from galleryvault.app.state import app_state
from galleryvault.db.models import Gallery, GalleryUpdate
from galleryvault.services.maintain import updates_finalize
from galleryvault.services.updates_worker import (
    finalize_gallery_update,
    gallery_updates_finalize_loop,
)

OLD_GID = 100
NEW_GID = 200
WAITING = "waiting for ingest"


class _FakeSession:
    def __init__(self, *, old_gallery, update_row, new_gallery, deleted):
        self.old_gallery = old_gallery
        self.update_row = update_row
        self.new_gallery = new_gallery
        self.deleted = deleted

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def begin(self):
        return self

    async def get(self, model, pk, **options):
        if model is Gallery:
            return self.old_gallery if self.old_gallery.id == pk else None
        if model is GalleryUpdate:
            return self.update_row if self.update_row.id == pk else None
        return None

    async def scalar(self, stmt):
        sql = str(stmt).lower()
        if "gallery_updates" in sql:
            return self.update_row
        return self.new_gallery

    async def execute(self, stmt):
        link = [(NEW_GID, OLD_GID)]
        return SimpleNamespace(all=lambda: link)

    async def scalars(self, stmt):
        class _Rows(list):
            def all(self):
                return list(self)

        return _Rows()

    async def delete(self, obj):
        self.deleted.append(obj)


def _make_galleries(tmp_path, *, new_dir_exists: bool, new_storage_type: str = "folder"):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    (old_dir / "001.jpg").write_bytes(b"old page")

    new_dir = tmp_path / "new"
    if new_dir_exists:
        new_dir.mkdir()
        (new_dir / "001.jpg").write_bytes(b"new page")

    old_gallery = Gallery(
        id=10,
        gid=OLD_GID,
        title="Old",
        storage_path=str(old_dir),
        storage_type="folder",
        local_rating=5,
        local_note="note",
        category="Manga",
    )
    new_gallery = Gallery(
        id=20,
        gid=NEW_GID,
        title="New",
        storage_path=str(new_dir),
        storage_type=new_storage_type,
        expunged=False,
        trashed=False,
    )
    update_row = GalleryUpdate(
        id=1,
        gallery_id=10,
        old_gid=OLD_GID,
        new_gid=NEW_GID,
        new_token="tok",
        title="Title",
        favcat=1,
        status="downloading",
    )
    return old_gallery, new_gallery, update_row


def _install(monkeypatch, *, old_gallery, update_row, new_gallery):
    deleted: list[object] = []
    session = _FakeSession(
        old_gallery=old_gallery,
        update_row=update_row,
        new_gallery=new_gallery,
        deleted=deleted,
    )
    monkeypatch.setattr(app_state, "session_factory", lambda: session)
    calls: list[object] = []
    monkeypatch.setattr(
        "galleryvault.services.deletion.delete_local_copy",
        lambda path, *args, **kwargs: calls.append(path) or True,
    )
    return deleted, calls


async def test_finalize_waits_when_new_gallery_not_ingested(tmp_path, monkeypatch):
    old_gallery, _, update_row = _make_galleries(tmp_path, new_dir_exists=True)
    deleted, delete_calls = _install(
        monkeypatch, old_gallery=old_gallery, update_row=update_row, new_gallery=None
    )

    reason = await finalize_gallery_update(
        SimpleNamespace(id=1, gallery_id=10, new_gid=NEW_GID)
    )

    assert reason is not None and WAITING in reason
    assert deleted == []
    assert update_row.status == "downloading"
    assert (update_row.error_message or "").startswith(WAITING)
    assert delete_calls == []
    assert (tmp_path / "old" / "001.jpg").exists()


async def test_finalize_waits_when_new_gallery_files_missing(tmp_path, monkeypatch):
    old_gallery, new_gallery, update_row = _make_galleries(
        tmp_path, new_dir_exists=False
    )
    deleted, delete_calls = _install(
        monkeypatch,
        old_gallery=old_gallery,
        update_row=update_row,
        new_gallery=new_gallery,
    )

    reason = await finalize_gallery_update(
        SimpleNamespace(id=1, gallery_id=10, new_gid=NEW_GID)
    )

    assert reason is not None and "files missing" in reason
    assert deleted == []
    assert update_row.status == "downloading"
    assert delete_calls == []
    assert (tmp_path / "old" / "001.jpg").exists()


async def test_finalize_completes_when_new_gallery_ingested(tmp_path, monkeypatch):
    old_gallery, new_gallery, update_row = _make_galleries(tmp_path, new_dir_exists=True)
    deleted, delete_calls = _install(
        monkeypatch,
        old_gallery=old_gallery,
        update_row=update_row,
        new_gallery=new_gallery,
    )

    reason = await finalize_gallery_update(
        SimpleNamespace(id=1, gallery_id=10, new_gid=NEW_GID)
    )

    assert reason is None
    assert deleted == [old_gallery]
    assert update_row.status == "completed"
    assert update_row.error_message is None
    assert new_gallery.local_rating == 5
    assert new_gallery.local_note == "note"
    assert new_gallery.category == "Manga"
    assert len(delete_calls) == 1


async def test_finalize_allows_cold_archive_copy_without_local_files(tmp_path, monkeypatch):
    old_gallery, new_gallery, update_row = _make_galleries(
        tmp_path, new_dir_exists=False, new_storage_type="cold"
    )
    deleted, _ = _install(
        monkeypatch,
        old_gallery=old_gallery,
        update_row=update_row,
        new_gallery=new_gallery,
    )

    reason = await finalize_gallery_update(
        SimpleNamespace(id=1, gallery_id=10, new_gid=NEW_GID)
    )

    assert reason is None
    assert deleted == [old_gallery]
    assert update_row.status == "completed"


class _LoopRow:
    id = 99
    download_task_id = 555
    new_gid = NEW_GID
    status = "downloading"


class _LoopRepo:
    def __init__(self, marked):
        self.marked = marked

    def __call__(self, session):
        return self

    async def downloading(self):
        return [_LoopRow()]

    async def mark_failed(self, update_id, error):
        self.marked.append((update_id, error))
        return True


class _LoopSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def begin(self):
        return self

    async def get(self, model, pk):
        return SimpleNamespace(status="success")


def _run_loop(monkeypatch, *, finalize, ticks: int, wait_limit: int):
    marked: list[tuple[int, str | None]] = []
    monkeypatch.setattr(app_state, "session_factory", lambda: _LoopSession())
    monkeypatch.setattr(updates_finalize, "GalleryUpdatesRepository", _LoopRepo(marked))
    monkeypatch.setattr(updates_finalize, "finalize_gallery_update", finalize)
    monkeypatch.setattr(updates_finalize, "FINALIZE_WAIT_LIMIT", wait_limit)
    updates_finalize._finalize_wait_counts.clear()

    seen = {"n": 0}

    async def fake_sleep(_delay):
        seen["n"] += 1
        if seen["n"] > ticks:
            raise RuntimeError("stop-loop")

    monkeypatch.setattr(updates_finalize.asyncio, "sleep", fake_sleep)
    return marked


async def test_finalize_loop_fails_update_after_wait_limit(monkeypatch):
    async def never_ingested(_row):
        return f"{WAITING}: new gallery not stored yet"

    marked = _run_loop(monkeypatch, finalize=never_ingested, ticks=2, wait_limit=2)

    with pytest.raises(RuntimeError, match="stop-loop"):
        await gallery_updates_finalize_loop()

    assert len(marked) == 1
    update_id, message = marked[0]
    assert update_id == 99
    assert "gave up waiting for ingest" in (message or "")
    assert "old copy kept" in (message or "")
    assert updates_finalize._finalize_wait_counts == {}


async def test_finalize_loop_resets_wait_count_after_success(monkeypatch):
    snapshots: list[dict[int, int]] = []

    async def waiting_then_done(_row):
        snapshots.append(dict(updates_finalize._finalize_wait_counts))
        return f"{WAITING}: new gallery not stored yet" if len(snapshots) == 1 else None

    marked = _run_loop(monkeypatch, finalize=waiting_then_done, ticks=3, wait_limit=5)

    with pytest.raises(RuntimeError, match="stop-loop"):
        await gallery_updates_finalize_loop()

    assert snapshots == [{}, {99: 1}, {}]
    assert marked == []
    assert updates_finalize._finalize_wait_counts == {}
