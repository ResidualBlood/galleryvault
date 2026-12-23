from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from test_dedup_decisions import CROSS, TITLE, api
from test_dedup_links import Book, pages

from galleryvault.app.routers import duplicates
from galleryvault.app.routers.duplicates import (
    DuplicateResolveRequest,
    dismiss_duplicate,
    duplicate_thumb,
    list_duplicates,
    resolve_duplicate,
    restore_duplicate,
)
from galleryvault.db.models import Gallery, GalleryFingerprint, TaskRun

__all__ = ["api"]


@pytest.mark.asyncio
async def test_list_duplicates(monkeypatch):
    groups_data = [
        {
            "gid": 12345,
            "copies": [
                {
                    "path": "/lib/g1",
                    "title": "Title 1",
                    "title_jpn": "タイトル1",
                    "tags": [{"namespace": "artist", "name": "foo"}],
                }
            ],
        }
    ]

    class FakeSession:
        pass

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_duplicates(self):
            return groups_data

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)

    res = await list_duplicates()
    assert set(res.keys()) == {"groups", "count"}
    assert res["count"] == 1
    assert len(res["groups"]) == 1
    assert "display_title" in res["groups"][0]["copies"][0]


@pytest.mark.asyncio
async def test_resolve_duplicate_outside_roots(tmp_path):
    body = DuplicateResolveRequest(path=str(tmp_path / "outside"), delete_others=False)
    with patch("galleryvault.app.routers.duplicates._in_roots", return_value=False):
        with pytest.raises(HTTPException) as exc_info:
            await resolve_duplicate(12345, body)
        assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_resolve_duplicate_group_not_found(tmp_path, monkeypatch):
    body = DuplicateResolveRequest(path=str(tmp_path / "copy"), delete_others=False)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_duplicates(self):
            return []

    async def fake_get_session():
        yield object()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)
    monkeypatch.setattr(duplicates, "_in_roots", lambda p: True)

    with pytest.raises(HTTPException) as exc_info:
        await resolve_duplicate(12345, body)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_dismiss_and_restore_duplicate(monkeypatch):
    class FakeSession:
        def begin(self):
            class _Ctx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    class FakeRepo:
        def __init__(self, session):
            pass

        async def set_duplicate_status(self, gid, status):
            return gid == 12345

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)

    res = await dismiss_duplicate(12345)
    assert res == {"status": "dismissed"}

    res2 = await restore_duplicate(12345)
    assert res2 == {"status": "open"}

    with pytest.raises(HTTPException) as exc_info:
        await dismiss_duplicate(99999)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_thumb_invalid_keys():
    for bad_key in ["", "../secret", "sub/dir", r"win\path", "/absolute", ".."]:
        with pytest.raises(HTTPException) as exc_info:
            await duplicate_thumb(bad_key)
        assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_thumb_valid_cached(tmp_path, monkeypatch):
    from types import SimpleNamespace

    thumb_root = tmp_path / "thumbs"
    dup_dir = thumb_root / "dup" / "validkey123"
    dup_dir.mkdir(parents=True)
    img_file = dup_dir / "0.jpg"
    img_file.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 10)

    fake_service = SimpleNamespace(root=thumb_root)
    monkeypatch.setattr(duplicates, "_get_thumb_service", lambda: fake_service)

    resp = await duplicate_thumb("validkey123")
    assert resp.status_code == 200
    assert Path(resp.path) == img_file


@pytest.mark.asyncio
async def test_cross_gid_get_without_scan(monkeypatch):
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    async def fake_list(session, kind, *, status=None, present=None):
        assert kind == "cross_gid"
        return []

    async def not_scanned(session, kind):
        return False

    monkeypatch.setattr(duplicates, "list_groups", fake_list)
    monkeypatch.setattr(duplicates, "kind_scanned", not_scanned)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res == {"ready": False, "count": 0, "groups": []}


@pytest.mark.asyncio
async def test_cross_gid_ready_from_scan_marker_without_groups(monkeypatch):
    """A clean scan stores a marker, so ``ready`` survives a zero-group result."""
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    async def fake_list(session, kind, *, status=None, present=None):
        return []

    async def scanned(session, kind):
        return True

    monkeypatch.setattr(duplicates, "list_groups", fake_list)
    monkeypatch.setattr(duplicates, "kind_scanned", scanned)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res == {
        "ready": True,
        "count": 0,
        "groups": [],
        "engine": "title",
        "total_groups": 0,
        "page": 1,
        "page_size": None,
        "counts": None,
        "stale": False,
    }


@pytest.mark.asyncio
async def test_cross_gid_get_serializes_persisted_group(monkeypatch):
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    items = [
        {
            "gallery_id": 101,
            "gid": 111,
            "title": "Work Title",
            "title_jpn": "作品タイトル",
            "storage_path": "/path/to/111-Work",
            "storage_type": "folder",
            "url": None,
            "favorited": False,
            "legacy_keys": ["alice|work_old"],
        },
        {
            "gallery_id": None,
            "gid": 222,
            "title": "Work Title [DL版]",
            "title_jpn": None,
            "storage_path": None,
            "storage_type": None,
            "url": "https://exhentai.org/g/222/token",
            "favorited": True,
            "legacy_keys": ["alice|work_old"],
        },
    ]
    from datetime import UTC, datetime

    row = SimpleNamespace(
        id=3,
        kind="cross_gid",
        group_key="alice|work",
        artist="alice",
        status="open",
        present=True,
        payload={"items": items},
        legacy_keys=["alice|work_old"],
        last_seen_at=datetime.now(UTC),
    )

    async def fake_list(session, kind, *, status=None, present=None):
        return [row]

    monkeypatch.setattr(duplicates, "list_groups", fake_list)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res["ready"] is True
    assert res["count"] == 1
    group = res["groups"][0]
    assert group["id"] == 3
    assert group["key"] == "alice|work"
    assert group["status"] == "open"
    assert "legacy_keys" not in group
    assert len(group["items"]) == 2

    # Local item
    local_it = group["items"][0]
    assert local_it["gallery_id"] == 101
    assert "display_title" in local_it
    assert local_it["favorited"] is False
    assert "legacy_keys" not in local_it

    # Cloud item
    cloud_it = group["items"][1]
    assert cloud_it["gallery_id"] is None
    assert cloud_it["url"] == "https://exhentai.org/g/222/token"
    assert cloud_it["favorited"] is True
    assert "display_title" in cloud_it
    assert "legacy_keys" not in cloud_it

    # Verify the persisted payload was not mutated
    assert "legacy_keys" in items[0]


@pytest.mark.asyncio
async def test_cross_gid_post_refresh(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from galleryvault.app.routers.duplicates import refresh_cross_gid_groups
    from galleryvault.app.state import app_state

    async def fake_scan(session_factory):
        return []

    scan_mock = AsyncMock(side_effect=fake_scan)
    monkeypatch.setattr(
        "galleryvault.services.duplicates.scan_library_cross_gid_groups",
        scan_mock,
    )
    from datetime import UTC, datetime

    row = SimpleNamespace(
        id=4,
        kind="cross_gid",
        group_key="bob|title",
        artist="bob",
        status="open",
        present=True,
        payload={
            "items": [
                {
                    "gallery_id": 201,
                    "gid": 333,
                    "title": "Bob Title",
                    "title_jpn": None,
                    "storage_path": "/data/333",
                    "storage_type": "cbz",
                    "url": None,
                    "favorited": True,
                }
            ]
        },
        last_seen_at=datetime.now(UTC),
    )

    async def fake_list(session, kind, *, status=None, present=None):
        return [row]

    monkeypatch.setattr(duplicates, "list_groups", fake_list)

    class MockSessionFactory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    monkeypatch.setattr(app_state, "session_factory", MockSessionFactory())

    res = await refresh_cross_gid_groups(session=object())

    assert res["ready"] is True
    assert res["count"] == 1
    assert res["groups"][0]["key"] == "bob|title"


def test_cross_gid_routes_are_limited_to_dismiss_and_restore():
    from galleryvault.app.routers.duplicates import router

    paths = [r.path for r in router.routes]
    cross_gid = [p for p in paths if p.startswith("/api/library/duplicates/cross-gid")]
    expected = {
        "/api/library/duplicates/cross-gid",
        "/api/library/duplicates/cross-gid/refresh",
        "/api/library/duplicates/cross-gid/{group_id}/dismiss",
        "/api/library/duplicates/cross-gid/{group_id}/restore",
    }
    assert set(cross_gid) == expected
    for p in cross_gid:
        assert "delete" not in p.lower()
        assert "ignore" not in p.lower()
        assert "remove" not in p.lower()
        assert "resolve" not in p.lower()


def _duplicates_client(monkeypatch, calls, *, groups=None):
    """Bare FastAPI app exposing only the duplicates router (HTTP-level tests)."""

    class FakeSession:
        pass

    class FakeRepo:
        def __init__(self, session):
            pass

        async def set_duplicate_status(self, gid, status):
            calls.append((gid, status))
            return gid == 12345

        async def list_duplicates(self):
            return list(groups or [])

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)
    mini = FastAPI()
    mini.include_router(duplicates.router)
    mini.dependency_overrides[duplicates.get_session] = fake_get_session
    return TestClient(mini)


def test_duplicate_status_route_open_and_dismissed(monkeypatch):
    calls: list[tuple[int, str]] = []
    with _duplicates_client(monkeypatch, calls) as client:
        resp = client.post("/api/scan/duplicates/12345/dismissed")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "dismissed"}

        resp = client.post("/api/scan/duplicates/12345/open")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "open"}

        # Legacy routes must keep working until B5 collapses them.
        resp = client.post("/api/scan/duplicates/12345/dismiss")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "dismissed"}

        resp = client.post("/api/scan/duplicates/12345/restore")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "open"}

    assert calls == [
        (12345, "dismissed"),
        (12345, "open"),
        (12345, "dismissed"),
        (12345, "open"),
    ]


def test_duplicate_status_route_rejects_unknown(monkeypatch):
    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(duplicates, "_in_roots", lambda path: True)
    with _duplicates_client(monkeypatch, calls) as client:
        resp = client.post("/api/scan/duplicates/12345/resolved")
        assert resp.status_code == 422, resp.text
        assert calls == []

        # /resolve must not be shadowed by the {gid}/{status} route.
        resp = client.post(
            "/api/scan/duplicates/12345/resolve",
            json={"path": "/lib/copy", "delete_others": False},
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == "duplicate group not found"


# -- content engine lists (spec §8.1, §8.3) -------------------------------------

REFRESH = f"{CROSS}/refresh"

#: One pair for each shape a group can take.
MIXED = (
    Book(10, pages("a", 12)),
    Book(11, pages("a", 12)),
    Book(20, (*pages("c", 19), "c-one")),
    Book(21, (*pages("c", 19), "c-two")),
    Book(30, pages("b", 8), authors=("kite",)),
    Book(31, pages("b", 30), authors=("kite",)),
    Book(40, title=TITLE),
    Book(41, title=f"{TITLE} [Digital]"),
    Book(50, pages("d", 10)),
    Book(51, pages("d", 10), look=pages("d-unseen", 10), exact=False),
)

LINK_FIELDS = {
    "gid_a",
    "gid_b",
    "tier",
    "kind",
    "redundant_gid",
    "inside_gid",
    "shared",
    "a_in_b",
    "b_in_a",
    "looks_matched",
    "coverage",
    "decision",
}


async def _mixed(api) -> None:
    await api.fill(books=MIXED, clouds=())
    await api.settle()
    async with api.factory() as session, session.begin():
        await session.execute(update(Gallery).values(page_count=12))
    api.use("content")


def _by_first_gid(body) -> dict[int, dict]:
    return {min(item["gid"] for item in group["items"]): group for group in body["groups"]}


async def test_content_groups_have_the_contract_shape(api) -> None:
    await _mixed(api)

    body = await api.get(CROSS)

    assert (body["engine"], body["page"], body["page_size"], body["stale"]) == (
        "content",
        1,
        None,
        False,
    )
    assert body["count"] == body["total_groups"] == 5
    assert body["counts"] == {"deletable": 2, "version": 1, "review": 2}
    # deletable, then version, then review with the stronger evidence first
    assert [group["tier"] for group in body["groups"]] == [
        "deletable",
        "deletable",
        "version",
        "review",
        "review",
    ]
    assert [group["kind"] for group in body["groups"][3:]] == ["size_match", "title"]

    groups = _by_first_gid(body)
    same = groups[10]
    assert (same["id"], same["status"], same["whole_gid"], same["part_gids"]) == (
        None,
        "open",
        None,
        [],
    )
    assert same["items"][0]["gid"] == same["keeper_gid"]
    assert same["redundant_gids"] == [item["gid"] for item in same["items"][1:]]
    assert [item["role"] for item in same["items"]] == ["keeper", "redundant"]
    assert set(same["links"][0]) == LINK_FIELDS
    assert same["links"][0]["decision"] is None
    item = same["items"][0]
    assert item["cover_url"] == f"/api/galleries/{item['gallery_id']}/thumb/0"
    assert item["cover_data"] is None
    assert item["display_title"] == f"Invented Volume Number {item['gid']}"
    assert "storage_path" not in item

    contained = groups[30]
    assert (contained["keeper_gid"], contained["redundant_gids"]) == (31, [30])
    assert [item["gid"] for item in contained["items"]] == [31, 30]

    version = groups[20]
    assert (version["keeper_gid"], version["redundant_gids"]) == (None, [])
    assert [item["role"] for item in version["items"]] == ["member", "member"]


async def test_content_groups_filter_search_and_page(api) -> None:
    await _mixed(api)

    review = await api.get(CROSS, tier="review")
    assert [group["kind"] for group in review["groups"]] == ["size_match", "title"]
    assert review["total_groups"] == 2
    # the totals per tier do not follow the filter
    assert review["counts"] == {"deletable": 2, "version": 1, "review": 2}

    second = await api.get(CROSS, tier="review", page=2, page_size=1)
    assert (second["count"], second["total_groups"], second["page"], second["page_size"]) == (
        1,
        2,
        2,
        1,
    )
    assert second["groups"][0]["kind"] == "title"

    found = await api.get(CROSS, q="lantern keeper")
    assert [group["kind"] for group in found["groups"]] == ["title"]
    assert found["total_groups"] == 1

    past = await api.get(CROSS, page=9, page_size=5)
    assert (past["groups"], past["total_groups"]) == ([], 5)

    for params in ({"page": 0}, {"page_size": 201}, {"tier": "other"}):
        assert (await api.http.get(CROSS, params=params)).status_code == 422


async def test_content_is_ready_after_one_finished_computation(api) -> None:
    await _mixed(api)
    assert (await api.get(CROSS))["ready"] is False

    async with api.factory() as session, session.begin():
        session.add(TaskRun(name="dedup-compute", run_id="made-up", status="success"))

    assert (await api.get(CROSS))["ready"] is True


async def test_refresh_marks_every_relation_stale(api) -> None:
    await _mixed(api)

    api.use("content", worker=False)
    refused = await api.post(REFRESH, status=409)
    assert refused["detail"]["code"] == "worker_disabled"

    api.use("content")
    body = await api.post(REFRESH, status=202)
    assert (body["engine"], body["stale"]) == ("content", True)
    async with api.factory() as session:
        rows = (await session.scalars(select(GalleryFingerprint))).all()
    assert rows
    assert all(row.links_revision != row.revision for row in rows)

    again = await api.post(REFRESH, status=409)
    assert again["detail"]["code"] == "task_running"


@pytest.mark.parametrize("action", ["dismiss", "restore"])
async def test_row_actions_are_refused_under_the_content_engine(api, action) -> None:
    api.use("content")

    result = await api.post(f"{CROSS}/1/{action}", status=409)

    assert result["detail"]["code"] == "engine_mismatch"


async def scan_marker(api) -> None:
    """Rows written by hand have no scan behind them."""
    async with api.factory() as session, session.begin():
        session.add(
            TaskRun(
                name="duplicates-cross-gid",
                run_id="made-up",
                status="success",
                completed_at=datetime.now(UTC),
            )
        )


async def test_title_engine_groups_can_be_paged(api) -> None:
    for key, members in (("one|a", [10, 11]), ("two|b", [20, 21])):
        await api.old_group(members, key=key, status="open")
    await scan_marker(api)

    body = await api.get(CROSS, page=2, page_size=1)

    assert (body["engine"], body["count"], body["total_groups"]) == ("title", 1, 2)
    assert (body["page"], body["page_size"], body["counts"], body["stale"]) == (2, 1, None, False)


@pytest.mark.parametrize(("engine", "expected"), [("title", None), ("content", {"keep": "a"})])
async def test_the_deletion_suggestion_shows_only_under_the_content_engine(
    api, monkeypatch, engine, expected
) -> None:
    class Stored:
        def __init__(self, session) -> None:
            pass

        async def list_duplicates(self):
            return [{"gid": 1, "copies": [], "suggestion": {"keep": "a"}}]

    api.use(engine)
    monkeypatch.setattr(duplicates, "GalleryRepository", Stored)

    body = await api.get("/api/scan/duplicates")

    assert body["groups"][0]["suggestion"] == expected

