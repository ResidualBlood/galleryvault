from __future__ import annotations

import pytest

from galleryvault.services.duplicates import (
    _core_effective_length,
    artist_from_title,
    calculate_duplicate_score,
    duplicate_group_is_ignored,
    extract_duplicate_artist_and_core,
    find_duplicate_groups,
    find_gallery_duplicate_groups,
    normalize_title,
)


def _make_item(
    gid: int,
    title: str,
    gallery_id: int | None = None,
    favcat: int = 1,
    token: str = "tok",
    url: str = "",
    file_size: int = 1000,
) -> tuple[int, int, str, str, str, int | None, int | None, object, object]:
    return (favcat, gid, token, title, url, gallery_id, file_size, None, None)


def test_a1_noise_brackets_collapse():
    items = [
        _make_item(101, "[Alice] LongTitle [DL版]"),
        _make_item(102, "[Alice] LongTitle [無修正]"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "alice|longtitle"
    assert groups[0]["artist"] == "alice"
    assert {it["gid"] for it in groups[0]["items"]} == {101, 102}


def test_a2_event_prefix_stripped():
    items = [
        _make_item(101, "(C100) [Alice] LongTitle"),
        _make_item(102, "[Alice] LongTitle"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "alice|longtitle"
    assert {it["gid"] for it in groups[0]["items"]} == {101, 102}


def test_a3_noise_parenthesis_stripped():
    items = [
        _make_item(101, "GreatTitle (無修正)"),
        _make_item(102, "GreatTitle"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "|greattitle"
    assert groups[0]["artist"] is None
    assert {it["gid"] for it in groups[0]["items"]} == {101, 102}


def test_a4_vol_suffix_not_stripped():
    items = [
        _make_item(101, "[Alice] LongTitle vol.1"),
        _make_item(102, "[Alice] LongTitle vol.2"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a5_chapter_suffix_not_stripped():
    items = [
        _make_item(101, "[Alice] LongTitle 前編"),
        _make_item(102, "[Alice] LongTitle 後編"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a6_different_artists_do_not_group():
    items = [
        _make_item(101, "[Alice] SameTitle"),
        _make_item(102, "[Bob] SameTitle"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a7_single_artist_and_empty_artist_group():
    items = [
        _make_item(101, "[Alice] SameTitle"),
        _make_item(102, "SameTitle"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "alice|sametitle"
    assert groups[0]["artist"] == "alice"
    assert {it["gid"] for it in groups[0]["items"]} == {101, 102}


def test_a8_two_artists_and_empty_do_not_bridge():
    items = [
        _make_item(101, "[Alice] SameWork"),
        _make_item(102, "[Bob] SameWork"),
        _make_item(103, "SameWork"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0

    items_multi = [
        _make_item(101, "[Alice] SameWork"),
        _make_item(102, "[Alice] SameWork [DL版]"),
        _make_item(201, "[Bob] SameWork"),
        _make_item(202, "[Bob] SameWork [DL版]"),
        _make_item(301, "SameWork"),
        _make_item(302, "SameWork [DL版]"),
    ]
    groups_multi = find_duplicate_groups(items_multi, gallery_titles={})
    assert len(groups_multi) == 3
    keys = {g["key"] for g in groups_multi}
    assert keys == {"alice|samework", "bob|samework", "|samework"}


def test_a9_tag_map_artist_matches():
    items = [
        _make_item(101, "[Alice] LongTitleBook", gallery_id=1),
        _make_item(102, "LongTitleBook", gallery_id=2),
    ]
    tag_map = {
        2: [("artist", "alice")],
    }
    groups = find_duplicate_groups(items, gallery_titles={}, tag_map=tag_map)
    assert len(groups) == 1
    assert groups[0]["key"] == "alice|longtitlebook"
    assert {it["gid"] for it in groups[0]["items"]} == {101, 102}


def test_a10_cjk_effective_length():
    assert _core_effective_length("初恋本") == 6
    assert _core_effective_length("abc") == 3
    items = [
        _make_item(101, "[Alice] 初恋本"),
        _make_item(102, "[Alice] 初恋本 [DL版]"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "alice|初恋本"


def test_short_ascii_title_skipped():
    items = [
        _make_item(101, "[Alice] Title [DL版]"),
        _make_item(102, "[Alice] Title [無修正]"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a11_legacy_keys_ignore_backward_compatibility():
    items = [
        _make_item(101, "(C100) [Alice] MyTestTitle"),
        _make_item(102, "[Alice] MyTestTitle"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    grp = groups[0]
    old_raw_legacy_key = f"{artist_from_title('(C100) [Alice] MyTestTitle') or ''}|{normalize_title('(C100) [Alice] MyTestTitle')}"
    assert old_raw_legacy_key in grp.get("legacy_keys", [])

    ignored_keys = {old_raw_legacy_key}
    assert duplicate_group_is_ignored(grp, ignored_keys) is True


def test_a12_ignore_group_by_key_and_gid_subset():
    group = {
        "key": "alice|mytitle",
        "artist": "alice",
        "items": [{"gid": 101}, {"gid": 102}],
        "legacy_keys": ["alice|oldtitle"],
    }
    assert duplicate_group_is_ignored(group, {"alice|mytitle"}) is True
    assert duplicate_group_is_ignored(group, {"alice|oldtitle"}) is True
    assert duplicate_group_is_ignored(group, set(), [{101, 102, 103}]) is True
    assert duplicate_group_is_ignored(group, set(), [set()]) is False
    assert duplicate_group_is_ignored(group, {"other|key"}, [{201, 202}]) is False


def test_a13_calculate_duplicate_score_values():
    a = {"artists": {"alice"}, "core": "longtitle", "core_len": 9}
    b = {"artists": {"alice"}, "core": "longtitle", "core_len": 9}
    score, can_edge = calculate_duplicate_score(a, b)
    assert score == 65
    assert can_edge is True

    c = {"artists": set(), "core": "longtitle", "core_len": 9}
    score, can_edge = calculate_duplicate_score(a, c)
    assert score == 55
    assert can_edge is True

    d = {"artists": {"bob"}, "core": "longtitle", "core_len": 9}
    score, can_edge = calculate_duplicate_score(a, d)
    assert score == 35
    assert can_edge is False

    e = {"artists": {"alice"}, "core": "othertitle", "core_len": 10}
    score, can_edge = calculate_duplicate_score(a, e)
    assert score == 30
    assert can_edge is False


def test_normalize_title_behavior_unchanged():
    assert normalize_title("[DL版] Sample 123!") == "sample123"
    assert normalize_title("Title [DL版]") == "title"


def test_legacy_key_formula_unchanged():
    raw = "[Alice] MyBook [DL版]"
    assert f"{artist_from_title(raw) or ''}|{normalize_title(raw)}" == "alice|mybook"


def test_a16_strip_gid_prefix_groups():
    raw1 = "3162165-[へんりいだ]はつこいりぼん。[中文翻译][無修loli整理丶重嵌][無修正][DL版][335p]"
    raw2 = "3169181-[へんりいだ]はつこいりぼん。[中文翻译][無修loli整理丶重嵌][無修正][DL版][335p]"
    items = [
        _make_item(3162165, raw1),
        _make_item(3169181, raw2),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert groups[0]["key"] == "へんりいだ|はつこいりぼん"
    assert groups[0]["artist"] == "へんりいだ"
    assert {it["gid"] for it in groups[0]["items"]} == {3162165, 3169181}


def test_a17_motto_not_grouped():
    items = [
        _make_item(2926043, "[へんりいだ] もっと！はつこいりぼん。 [無修正] [DL版]"),
        _make_item(3162165, "[へんりいだ]はつこいりぼん。 [無修正] [DL版]"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a18_dup_paren_alt_primary_alt_group():
    raw1 = "3057579-[ぽんこっちゃん] 仲良しアプリ (やらしい気分になるアプリ♡ 姉と俺と妹と) [中国翻訳] [無修正] [DL版]"
    raw2 = "[ぽんこっちゃん] やらしい気分になるアプリ♡ 姉と俺と妹と [中国翻訳] [無修正] [DL版]"
    items = [
        _make_item(3057579, raw1),
        _make_item(2785434, raw2),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 1
    assert "やらしい気分になるアプリ姉と俺と妹と" in groups[0]["key"]
    assert groups[0]["artist"] == "ぽんこっちゃん"
    assert {it["gid"] for it in groups[0]["items"]} == {3057579, 2785434}


def test_a19_alt_alt_forbidden():
    items = [
        _make_item(101, "[Alice] FooBook (Touhou Project)"),
        _make_item(102, "[Alice] BarBook (Touhou Project)"),
    ]
    groups = find_duplicate_groups(items, gallery_titles={})
    assert len(groups) == 0


def test_a20_strip_gid_prefix_dash_behavior():
    raw = "3162165-[へんりいだ]はつこいりぼん。"
    artist_with_gid, core_with_gid, _ = extract_duplicate_artist_and_core(raw, gid=3162165)
    assert artist_with_gid == "へんりいだ"
    assert core_with_gid == "はつこいりぼん"

    artist_no_gid, _, _ = extract_duplicate_artist_and_core(raw, gid=None)
    assert artist_no_gid == "3162165"


def test_opt_lib_xgid_library_galleries_scan():
    galleries = [
        {
            "id": 6230,
            "gid": 3162165,
            "title": "3162165-[へんりいだ]はつこいりぼん。[中文翻译][無修loli整理丶重嵌][無修正][DL版][335p]",
            "title_jpn": None,
        },
        {
            "id": 6173,
            "gid": 2926043,
            "title": "2926043-[へんりいだ] もっと！はつこいりぼん。 [無修正] [DL版]",
            "title_jpn": None,
        },
        {
            "id": 6431,
            "gid": 3169181,
            "title": "3169181-[へんりいだ]はつこいりぼん。[中文翻译][無修loli整理丶重嵌][無修正][DL版][335p]",
            "title_jpn": None,
        },
        {
            "id": 5933,
            "gid": 3057579,
            "title": "3057579-[ぽんこっちゃん] 仲良しアプリ (やらしい気分になるアプリ♡ 姉と俺と妹と) [中国翻訳] [無修正] [DL版]",
            "title_jpn": None,
        },
        {
            "id": 5927,
            "gid": 2785434,
            "title": "[Poncocchan] Yarashii Kibun ni Naru Appli Ane to Ore to Imouto to [Chinese] [Decensored] [Digital]",
            "title_jpn": "[ぽんこっちゃん] やらしい気分になるアプリ♡ 姉と俺と妹と [中国翻訳] [無修正] [DL版]",
        },
    ]
    tag_map = {
        6230: [("artist", "henreader")],
        6173: [("artist", "henreader")],
        6431: [("artist", "henreader")],
        5933: [("artist", "poncocchan")],
        5927: [("artist", "poncocchan")],
    }
    groups = find_gallery_duplicate_groups(galleries, tag_map=tag_map)

    assert len(groups) == 2

    group_gids = [{it["gid"] for it in g["items"]} for g in groups]
    assert {3162165, 3169181} in group_gids
    assert {3057579, 2785434} in group_gids


@pytest.mark.asyncio
async def test_cross_gid_same_gid_local_fav_single_item(monkeypatch):
    from unittest.mock import MagicMock

    from galleryvault.services.duplicates import scan_library_cross_gid_groups

    g1 = MagicMock()
    g1.id = 10
    g1.gid = 1001
    g1.title = "[Alice] My Book"
    g1.title_jpn = None
    g1.file_size = 1000
    g1.pages = 20
    g1.storage_path = "/lib/1001"
    g1.storage_type = "folder"
    g1.url = None
    g1.token = None
    g1.thumb = None

    fav1 = MagicMock()
    fav1.id = 999
    fav1.gid = 1001
    fav1.title = "[Alice] My Book (Cloud Edition)"
    fav1.url = "https://exhentai.org/g/1001/tok1"
    fav1.token = "tok1"
    fav1.file_size = 1000
    fav1.thumb = "https://exhentai.org/t/1001.jpg"

    fav2 = MagicMock()
    fav2.id = 888
    fav2.gid = 1002
    fav2.title = "[Alice] My Book [DL版]"
    fav2.url = "https://exhentai.org/g/1002/tok2"
    fav2.token = "tok2"
    fav2.file_size = 2000
    fav2.thumb = "https://exhentai.org/t/1002.jpg"

    class MockSession:
        async def scalars(self, stmt):
            class _Result:
                def all(self):
                    stmt_str = str(stmt)
                    if "favorite_items" in stmt_str:
                        return [fav1, fav2]
                    return [g1]

            return _Result()

    class MockRepo:
        def __init__(self, session):
            pass

        async def tags_for_gallery_ids(self, ids):
            return {}

        async def ignored_duplicate_keys(self):
            return set()

        async def ignored_duplicates(self):
            return []

    class MockSessionFactory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self):
                    return MockSession()

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    monkeypatch.setattr("galleryvault.db.repository.FavoritesRepository", MockRepo)

    groups = await scan_library_cross_gid_groups(MockSessionFactory())
    assert len(groups) == 1
    items = groups[0]["items"]

    items_1001 = [it for it in items if it["gid"] == 1001]
    assert len(items_1001) == 1
    item_1001 = items_1001[0]
    assert item_1001["gallery_id"] == 10
    assert item_1001["gallery_id"] != 999
    assert item_1001["favorited"] is True
    assert item_1001["storage_path"] == "/lib/1001"

    items_1002 = [it for it in items if it["gid"] == 1002]
    assert len(items_1002) == 1
    assert items_1002[0]["gallery_id"] is None
    assert items_1002[0]["favorited"] is True
    assert len(items) == 2

    class MockSingleSession:
        async def scalars(self, stmt):
            class _Result:
                def all(self):
                    stmt_str = str(stmt)
                    if "favorite_items" in stmt_str:
                        return [fav1]
                    return [g1]

            return _Result()

    class MockSingleSessionFactory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self):
                    return MockSingleSession()

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    single_groups = await scan_library_cross_gid_groups(MockSingleSessionFactory())
    assert len(single_groups) == 0


def test_cross_gid_diff_gid_local_and_pure_cloud_and_no_fav_item_id_leak():
    candidates = [
        {"id": 20, "gid": 2001, "title": "[Bob] Bob Work", "title_jpn": None},
        {
            "gallery_id": None,
            "gid": 2002,
            "title": "[Bob] Bob Work [無修正]",
            "title_jpn": None,
            "url": "https://exhentai.org/g/2002/token123",
            "token": "token123",
            "file_size": 123456,
            "thumb": "https://exhentai.org/t/thumb.jpg",
            "favorited": True,
        },
    ]
    groups = find_gallery_duplicate_groups(candidates, fav_gids={2002})
    assert len(groups) == 1
    items = groups[0]["items"]
    assert len(items) == 2
    local_it = next(it for it in items if it["gid"] == 2001)
    assert local_it["gallery_id"] == 20
    assert local_it["favorited"] is False

    cloud_it = next(it for it in items if it["gid"] == 2002)
    assert cloud_it["gallery_id"] is None
    assert cloud_it["url"] == "https://exhentai.org/g/2002/token123"
    assert cloud_it["favorited"] is True
    assert cloud_it.get("gallery_id") is None


def test_cross_gid_local_only_not_favorited():
    galleries = [
        {"id": 30, "gid": 3001, "title": "[Charlie] Adventure", "title_jpn": None},
        {"id": 31, "gid": 3002, "title": "[Charlie] Adventure [DL版]", "title_jpn": None},
    ]
    groups = find_gallery_duplicate_groups(galleries, fav_gids=set())
    assert len(groups) == 1
    for it in groups[0]["items"]:
        assert it["favorited"] is False


@pytest.mark.asyncio
async def test_scan_library_cross_gid_groups_ignores_legacy_favorite_ignores(monkeypatch):
    from unittest.mock import MagicMock

    from galleryvault.services.duplicates import scan_library_cross_gid_groups

    g1 = MagicMock()
    g1.id = 1
    g1.gid = 4001
    g1.title = "[David] Magic Quest"
    g1.title_jpn = None
    g1.file_size = 1000
    g1.pages = 20
    g1.storage_path = "/lib/4001"
    g1.storage_type = "folder"
    g1.url = None
    g1.token = None
    g1.thumb = None

    g2 = MagicMock()
    g2.id = 2
    g2.gid = 4002
    g2.title = "[David] Magic Quest [DL版]"
    g2.title_jpn = None
    g2.file_size = 1000
    g2.pages = 20
    g2.storage_path = "/lib/4002"
    g2.storage_type = "folder"
    g2.url = None
    g2.token = None
    g2.thumb = None

    class MockSession:
        async def scalars(self, stmt):
            class _Result:
                def all(self):
                    stmt_str = str(stmt)
                    if "favorite_items" in stmt_str:
                        return []
                    return [g1, g2]

            return _Result()

    class MockRepo:
        def __init__(self, session):
            pass

        async def tags_for_gallery_ids(self, ids):
            return {}

        async def ignored_duplicate_keys(self):
            return {"david|magicquest"}

        async def ignored_duplicates(self):
            return [{"key": "david|magicquest", "title": "Magic Quest", "gids": [4001, 4002]}]

    class MockSessionFactory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self):
                    return MockSession()

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    monkeypatch.setattr("galleryvault.db.repository.FavoritesRepository", MockRepo)

    groups = await scan_library_cross_gid_groups(MockSessionFactory())
    assert [g["key"] for g in groups] == ["david|magicquest"]


def test_cross_gid_duplicate_item_category_and_pages():
    candidates = [
        {
            "id": 101,
            "gid": 5001,
            "title": "[Author] Duplicate Test Work Vol.1",
            "category": "Manga",
            "page_count": 42,
        },
        {
            "gallery_id": None,
            "gid": 5002,
            "title": "[Author] Duplicate Test Work Vol.1 [Digital]",
            "favcat": 2,
            "url": "https://exhentai.org/g/5002/tok5002",
        },
    ]
    groups = find_gallery_duplicate_groups(candidates)
    assert len(groups) == 1
    items = groups[0]["items"]
    assert len(items) == 2

    local_item = next(it for it in items if it["gid"] == 5001)
    assert local_item["category"] == "Manga"
    assert local_item["pages"] == 42
    assert local_item["favcat"] is None

    cloud_item = next(it for it in items if it["gid"] == 5002)
    assert cloud_item["category"] is None
    assert cloud_item["favcat"] == 2
    assert cloud_item["pages"] is None


@pytest.mark.asyncio
async def test_resolve_duplicate_delete_others_safe_transaction_success(tmp_path, monkeypatch):
    from pathlib import Path
    from typing import Any

    from sqlalchemy.exc import InvalidRequestError

    from galleryvault.app.routers import duplicates as duplicates_router
    from galleryvault.app.routers.duplicates import DuplicateResolveRequest, resolve_duplicate

    class StrictTransactionSession:
        def __init__(self) -> None:
            self._in_trans: bool = False
            self.commit_count: int = 0
            self.rollback_count: int = 0

        def in_transaction(self) -> bool:
            return self._in_trans

        def trigger_select_autobegin(self) -> None:
            self._in_trans = True

        def begin(self):
            if self._in_trans:
                raise InvalidRequestError(
                    "A transaction is already begun on this Session. "
                    "Use subtransactions=True or nested transactions for nested begin() blocks."
                )
            self._in_trans = True

            class _BeginCtx:
                def __init__(self, parent: StrictTransactionSession) -> None:
                    self.parent = parent

                async def __aenter__(self):
                    return self.parent

                async def __aexit__(self, exc_type, exc_val, exc_tb):
                    if exc_type is not None:
                        self.parent.rollback_count += 1
                        self.parent._in_trans = False
                        return False
                    self.parent.commit_count += 1
                    self.parent._in_trans = False
                    return False

            return _BeginCtx(self)

        async def commit(self) -> None:
            self.commit_count += 1
            self._in_trans = False

        async def rollback(self) -> None:
            self.rollback_count += 1
            self._in_trans = False

    session = StrictTransactionSession()

    chosen_file = tmp_path / "chosen.cbz"
    chosen_file.write_bytes(b"chosen-cbz-data")
    other_file = tmp_path / "other.cbz"
    other_file.write_bytes(b"other-cbz-data")

    gid = 98765
    initial_groups = [
        {
            "gid": gid,
            "copies": [
                {"path": str(chosen_file), "title": "Chosen Copy"},
                {"path": str(other_file), "title": "Other Copy"},
            ],
        }
    ]

    deleted_gids: list[int] = []
    ingested_metas: list[Any] = []

    class FakeGalleryRepo:
        def __init__(self, s: StrictTransactionSession) -> None:
            self.session = s

        async def list_duplicates(self) -> list[dict[str, Any]]:
            self.session.trigger_select_autobegin()
            if gid in deleted_gids:
                return []
            return initial_groups

        async def delete_duplicate(self, target_gid: int) -> None:
            deleted_gids.append(target_gid)

    class FakeIngestService:
        def __init__(self, s: StrictTransactionSession) -> None:
            self.session = s

        async def ingest(self, metas: list[Any]) -> None:
            ingested_metas.extend(metas)

    async def fake_scan_copy(path: Path) -> dict[str, Any]:
        return {"gid": gid, "path": str(path), "title": "Scanned Title"}

    monkeypatch.setattr(duplicates_router, "GalleryRepository", FakeGalleryRepo)
    monkeypatch.setattr(duplicates_router, "GalleryIngestService", FakeIngestService)
    monkeypatch.setattr(duplicates_router, "_scan_copy", fake_scan_copy)
    monkeypatch.setattr(duplicates_router, "_in_roots", lambda p: True)

    body = DuplicateResolveRequest(path=str(chosen_file), delete_others=True)

    result = await resolve_duplicate(gid=gid, body=body, session=session)

    assert result["count"] == 0
    assert result["groups"] == []
    assert gid in deleted_gids
    assert len(ingested_metas) == 1
    assert ingested_metas[0]["path"] == str(chosen_file)

    assert chosen_file.exists() is True
    assert other_file.exists() is False

    assert session.commit_count >= 2
    assert session.rollback_count == 0



