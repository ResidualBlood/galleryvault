"""Gallery-updates tracking: re-uploaded (new-gid) ExHentai versions.

Tests the title normalization, the detection scan (idempotent, gid-in-fav
excluded), the download enqueue, and the API surface.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from galleryvault.app.routers import updates as updates_router
from galleryvault.app.state import app_state
from galleryvault.db.repositories.updates import GalleryUpdatesRepository
from galleryvault.services.maintain import updates_detect, updates_finalize
from galleryvault.services.maintain.updates_normalize import split_title_parts
from galleryvault.services.updates_worker import (
    detect_gallery_updates,
    finalize_updates_for_new_gid,
    gallery_updates_finalize_loop,
    normalize_update_title,
    run_gallery_updates,
)


class _Res:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def all(self):
        return self._rows


@pytest.fixture(autouse=True)
def reset_updates_state() -> None:
    app_state.task_manager.gallery_updates_state.update(
        {"detecting": False, "found": 0, "last_error": None, "last_run": None, "last_detected_at": None}
    )
    yield


# --- title normalization ----------------------------------------------------


def test_normalize_update_title_strips_prefix_variants_punctuation():
    n = normalize_update_title
    assert n("123-[Circle] Title (Date) [中国翻訳] [DL版]") == "circletitledate"
    assert n("[高嶋しょあ] 押しかけヴァンプ - My little vamp (COMIC 2024年12月号)") == (
        "高嶋しょあ押しかけヴァンプmylittlevampcomic2024年12月号"
    )
    assert n("AI generated large insertions and size difference") == "aigeneratedlargeinsertionsandsizedifference"
    assert n("  101-gid prefix title  ") == "gidprefixtitle"
    # Serialized chapter/episode range normalization
    assert n("[Kase Daiki] Real o Tsuikyuu 1-4 | 追求真實感 1-4 [Chinese]") == (
        n("[Kase Daiki] Real o Tsuikyuu 1-5 | 追求真實感 1-5 [Chinese]")
    )
    assert n("3240842-[にぎりうさぎ] 呪いのせいでMPが足りません!! ①〜⑨ [中国翻訳]") == (
        n("[にぎりうさぎ] 呪いのせいでMPが足りません!!【全話】[中国翻訳]")
    )
    assert n("3181885-[湊ゆう] えちんぽカード (01-06)") == n("[湊ゆう] えちんぽカード (01-10)")
    assert n("2896212-[雪村] セフレ契約結んじゃいました… 第1-7 話 [中国翻訳]") == (
        n("[雪村] セフレ契約結んじゃいました… 第1-10 話 [中国翻訳]")
    )
    assert n("3037111-[武田] だれでも抱けるキミが好き  喜欢来者不拒的你 [连载中]") == (
        n("[武田] だれでも抱けるキミが好き [進行中]")
    )


@pytest.mark.parametrize(
    "name",
    [
        "English Breakfast",
        "Colorful Days",
        "山田組",
        "Digital Lantern (Someone)",
        "Oakcolor",
        "長夜進行中",
        "9000Prototype",
        "架空組 (架空太郎)",
    ],
)
def test_a_name_holding_a_noise_word_stays_in_the_title(name):
    n = normalize_update_title
    for left, right in ("[]", "()", "【】"):
        titled = n(f"{left}{name}{right} Summer Days")
        assert titled != n("Summer Days")
        assert titled != n(f"{left}Another Circle{right} Summer Days")


@pytest.mark.parametrize(
    "note",
    [
        "English",
        "中国翻訳",
        "中国語",
        "DL版",
        "無修正",
        "AI Generated",
        "Digital",
        "Decensored",
        "Uncensored",
        "Digital, Uncensored",
        "Colorized",
        "Full Color",
        "進行中",
        "架空汉化组",
        "架空漢化組",
        "架空个人机翻",
        "架空字幕组",
        "架空漫画组",
        "中国語、英語、日本語",
        "アニメーション",
        "AI無修正",
        "Full Color Ban",
    ],
)
def test_a_release_note_is_still_removed(note):
    n = normalize_update_title
    assert n(f"Summer Days [{note}]") == n("Summer Days")
    assert n(f"Summer Days ({note})") == n("Summer Days")


@pytest.mark.parametrize("note", ["500Pics", "45P"])
def test_a_page_count_is_removed_from_square_brackets_only(note):
    n = normalize_update_title
    assert n(f"Summer Days [{note}]") == n("Summer Days")
    # In parentheses it tells one image pack from another.
    assert n(f"Summer Days ({note})") != n("Summer Days")


def test_a_bonus_named_in_parentheses_stays_in_the_title():
    n = normalize_update_title
    assert n("Summer Days [架空特典小冊子]") == n("Summer Days")
    # It may be the bonus booklet itself, a work of its own.
    assert n("Summer Days (架空特典小冊子)") != n("Summer Days")


def test_removing_a_note_does_not_cut_off_what_follows_it():
    n = normalize_update_title
    for note in ("[Chinese]", "[AI生成]", "(Uncensored)"):
        first = n(f"Summer Days {note} Extra Story")
        assert first == n("Summer Days Extra Story")
        assert first != n(f"Summer Days {note} Another Story")


def test_a_bar_inside_brackets_does_not_split_the_title():
    n = normalize_update_title
    for left, right in ("[]", "()", "【】"):
        maker = f"{left}Alpha | Harbor Works{right}"
        assert n(f"{maker} Summer Days") != n(f"{maker} Winter Nights")
        assert n(f"{maker} Summer Days | 架空の夏") == n(f"{maker} Summer Days")


def test_an_unclosed_bracket_does_not_swallow_the_bar():
    n = normalize_update_title
    assert n("[Alpha Summer Days | 架空の夏") == n("Alpha Summer Days")


def test_a_bar_inside_nested_brackets_does_not_split_the_title():
    assert split_title_parts("[Alpha (Harbor | Works)] Summer Days | 架空の夏") == [
        "[Alpha (Harbor | Works)] Summer Days",
        "架空の夏",
    ]


# --- detection scan ---------------------------------------------------------


async def test_detect_gallery_updates_finds_old_versions(monkeypatch):
    fav_rows = [
        (200, "tokb", "Title A", 0),
        (201, "tokc", "Title B", 1),
    ]
    gallery_rows = [
        (1, 100, "100-Title A [中国翻訳]", None),  # old version of fav 200 (title matches, gid not favorited)
        (2, 101, "Title B", None),  # title matches fav 201, gid not favorited
        (3, 200, "Title A", None),  # gid IS favorited -> excluded
        (4, 999, "Completely Different Title", None),
    ]

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    seen = []

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert len(seen) == 2
    assert {e["gallery_id"] for e in seen} == {1, 2}
    assert all(e["old_gid"] != 200 for e in seen)
    by_gid = {e["old_gid"]: e for e in seen}
    assert by_gid[100]["new_gid"] == 200 and by_gid[100]["new_token"] == "tokb"
    assert by_gid[101]["new_gid"] == 201
    assert app_state.task_manager.gallery_updates_state["found"] == 2
    assert app_state.task_manager.gallery_updates_state["last_error"] is None


async def test_detect_does_not_match_on_half_a_bracketed_name(monkeypatch):
    maker = "[Alpha | Harbor Works]"
    fav_rows = [(200, "tok", f"{maker} Summer Days", 0)]
    gallery_rows = [
        (1, 100, f"{maker} Winter Nights", None),
        (2, 101, f"{maker} Summer Days [Chinese]", None),
    ]
    seen = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            return _Res(fav_rows if "favorite_items" in str(stmt) else gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    monkeypatch.setattr(app_state, "session_factory", lambda: Sess())
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)

    await detect_gallery_updates()

    assert app_state.task_manager.gallery_updates_state["last_error"] is None
    assert [e["gallery_id"] for e in seen] == [2]


async def test_detect_gallery_updates_skips_already_tracked(monkeypatch):
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [(1, 100, "Title A", None)]

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    seen = []

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {1: SimpleNamespace(id=9, status="pending", gallery_id=1)}

        async def local_new_gids(self, gids):
            return set()

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert seen == []


async def test_detect_autofinalizes_with_parent_chain(monkeypatch):
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [(1, 100, "Title A", None)]
    finalized = []
    seen = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {1: SimpleNamespace(id=9, status="pending", gallery_id=1)}

        async def local_new_gids(self, gids):
            return {200}

        async def replacement_chain_pairs(self, pairs):
            return {(100, 200)}

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def ensure_row(self, entry):
            return 9

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect, "finalize_gallery_update", fake_finalize)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert seen == []
    assert finalized == [1]


async def test_detect_does_not_autofinalize_title_only_match(monkeypatch):
    """A title match with no official replace link must not delete unattended."""
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [(1, 100, "Title A", None)]
    finalized = []
    seen = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {}

        async def local_new_gids(self, gids):
            return {200}

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect, "finalize_gallery_update", fake_finalize)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert finalized == []
    assert len(seen) == 1
    assert seen[0]["gallery_id"] == 1
    assert seen[0]["new_gid"] == 200
    assert "status" not in seen[0]  # inserted as pending, user decides


async def test_detect_marks_many_to_one_ambiguous(monkeypatch):
    """One new gid matching several local galleries without a link is ambiguous."""
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [
        (1, 100, "Title A", None),
        (2, 101, "Title A", None),
    ]
    finalized = []
    seen = []
    parked = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {}

        async def local_new_gids(self, gids):
            return {200}

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

        async def mark_ambiguous(self, ids, error):
            parked.append((list(ids), error))
            return len(ids)

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect, "finalize_gallery_update", fake_finalize)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert finalized == []
    assert {e["old_gid"] for e in seen} == {100, 101}
    assert all(
        e["error_message"] == "ambiguous: 2 local galleries match" for e in seen
    )
    assert parked == []  # new rows carry the message themselves
async def test_detect_gallery_updates_skips_ignored_even_if_new_local(monkeypatch):
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [(1, 100, "Title A", None)]
    finalized = []
    seen = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {1: SimpleNamespace(id=9, status="ignored", gallery_id=1)}

        async def local_new_gids(self, gids):
            return {200}

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect, "finalize_gallery_update", fake_finalize)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert seen == []
    assert finalized == []


async def test_detect_gallery_updates_pins_active_download(monkeypatch):
    fav_rows = [(200, "tok", "Title A", 0)]
    gallery_rows = [(1, 100, "Title A", None)]
    seen = []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def execute(self, stmt):
            if "favorite_items" in str(stmt):
                return _Res(fav_rows)
            return _Res(gallery_rows)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def tracking_by_gallery_id(self):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def active_task_ids_for_gids(self, gids):
            return {200: 77}

        async def detect_many(self, entries, *, known_gallery_ids):
            seen.extend(entries)
            return len(entries)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)

    try:
        await detect_gallery_updates()
    finally:
        app_state.session_factory = orig_factory

    assert len(seen) == 1
    assert seen[0]["new_gid"] == 200
    assert seen[0]["status"] == "downloading"
    assert seen[0]["download_task_id"] == 77


# --- update execution -------------------------------------------------------


async def test_run_gallery_updates_enqueues_download(monkeypatch):
    created = []

    class FakeUpdate:
        status = "pending"
        id = 1
        new_gid = 500
        new_token = "tok"
        title = "New version"
        download_task_id = None
        confirmed_at = None

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return FakeUpdate()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def mark_confirmed(self, update_id, task_id):
            return None

    class Sess:
        def __init__(self):
            self._entered = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    async def fake_create(
        self, gid, token, title, mode, max_pages=None, quality=None
    ):
        created.append((gid, token, title, mode, quality))
        return SimpleNamespace(id=77)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect.DownloadRepository, "create", fake_create)

    try:
        result = await run_gallery_updates([1, 1])
    finally:
        app_state.session_factory = orig_factory

    assert result == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert created == [(500, "tok", "New version", "favorite", None)]


async def test_run_gallery_updates_wakes_download_worker(monkeypatch):
    notified: list[int] = []

    class FakeUpdate:
        status = "pending"
        id = 1
        new_gid = 501
        new_token = "tok"
        title = "New version"
        download_task_id = None
        confirmed_at = None

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return FakeUpdate()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def mark_confirmed(self, update_id, task_id):
            return None

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    class FakeDownloadRepo:
        def __init__(self, session, on_new_task=None):
            self._on_new_task = on_new_task

        async def create(self, *args, **kwargs):
            if self._on_new_task is not None:
                self._on_new_task()
            return SimpleNamespace(id=88)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect, "DownloadRepository", FakeDownloadRepo)
    monkeypatch.setattr(updates_detect, "notify_new_task", lambda: notified.append(1))

    try:
        result = await run_gallery_updates([1])
    finally:
        app_state.session_factory = orig_factory

    assert result == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert len(notified) >= 1


async def test_run_gallery_updates_archives(monkeypatch):
    created = []

    class FakeUpdate:
        status = "pending"
        id = 3
        new_gid = 501
        new_token = "tok2"
        title = "Archive version"
        download_task_id = None
        confirmed_at = None

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return FakeUpdate()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {}

        async def local_new_gids(self, gids):
            return set()

        async def mark_confirmed(self, update_id, task_id):
            return None

    class Sess:
        def __init__(self):
            self._entered = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    async def fake_create(
        self, gid, token, title, mode, max_pages=None, quality=None
    ):
        created.append((gid, token, title, mode, quality))
        return SimpleNamespace(id=78)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect.DownloadRepository, "create", fake_create)

    try:
        result = await run_gallery_updates([3], archive=True, quality="original")
    finally:
        app_state.session_factory = orig_factory

    assert result == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert created == [(501, "tok2", "Archive version", "archive", "original")]


async def test_run_gallery_updates_skips_ignored(monkeypatch):
    class FakeUpdate:
        status = "ignored"
        id = 2
        new_gid = 500
        new_token = "tok"
        title = "New version"
        download_task_id = None
        confirmed_at = None

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return FakeUpdate()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {}

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    called = []

    async def fake_create(self, gid, token, title, mode, max_pages=None, quality=None):
        called.append(gid)
        return SimpleNamespace(id=77)

    monkeypatch.setattr(updates_detect.DownloadRepository, "create", fake_create)

    try:
        result = await run_gallery_updates([2])
    finally:
        app_state.session_factory = orig_factory

    assert result == {"started": 0, "skipped": 1, "skipped_ambiguous": 0}
    assert called == []


async def test_run_gallery_updates_finalizes_when_already_local(monkeypatch):
    created = []
    finalized = []

    class FakeUpdate:
        status = "pending"
        id = 4
        gallery_id = 12
        new_gid = 500
        new_token = "tok"
        title = "New version"
        download_task_id = None
        confirmed_at = None

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return FakeUpdate()

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {}

        async def local_new_gids(self, gids):
            return {500}

        async def mark_confirmed(self, update_id, task_id):
            assert task_id is None, "should not enqueue"

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    async def fake_create(self, gid, token, title, mode, max_pages=None, quality=None):
        created.append(gid)
        return SimpleNamespace(id=77)

    async def fake_finalize(row):
        finalized.append((row.id, row.gallery_id))

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect.DownloadRepository, "create", fake_create)
    monkeypatch.setattr(updates_detect, "finalize_gallery_update", fake_finalize)

    try:
        result = await run_gallery_updates([4])
    finally:
        app_state.session_factory = orig_factory

    assert result == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert created == []
    assert finalized == [(4, 12)]


async def test_bulk_update_skips_ambiguous_title_matches(monkeypatch):
    class FakeUpdate:
        def __init__(self, update_id, new_gid):
            self.status = "pending"
            self.id = update_id
            self.new_gid = new_gid
            self.new_token = f"tok{new_gid}"
            self.title = f"Old {update_id}"
            self.download_task_id = None
            self.confirmed_at = None

    updates = {1: FakeUpdate(1, 500), 2: FakeUpdate(2, 501)}

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get_for_update(self, update_id):
            return updates[update_id]

        async def active_task_ids_for_gids(self, gids):
            return {}

        async def match_evidence(self, rows):
            return {
                1: {"match_source": "title", "ambiguous": True, "ambiguous_count": 2},
                2: {"match_source": "parent_chain", "ambiguous": True, "ambiguous_count": 2},
            }

        async def local_new_gids(self, gids):
            return set()

        async def mark_confirmed(self, update_id, task_id):
            return None

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    created = []

    async def fake_create(self, gid, token, title, mode, max_pages=None, quality=None):
        created.append(gid)
        return SimpleNamespace(id=700 + gid)

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_detect, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_detect.DownloadRepository, "create", fake_create)

    try:
        bulk = await run_gallery_updates([1, 2])
        forced = await run_gallery_updates([1], force=True)
    finally:
        app_state.session_factory = orig_factory

    # Bulk mode: the title-only N→1 row is parked, the parent-chain row runs.
    assert bulk == {"started": 1, "skipped": 1, "skipped_ambiguous": 1}
    # Explicit per-row confirmation processes the parked row.
    assert forced == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert created == [501, 500]


async def test_finalize_updates_for_new_gid_skips_ignored(monkeypatch):
    class FakeRepo:
        def __init__(self, session):
            pass

        async def actionable_by_new_gid(self, new_gid):
            return [
                SimpleNamespace(id=1, gallery_id=10, status="pending", confirmed_at=None),
                SimpleNamespace(id=2, gallery_id=11, status="downloading", confirmed_at=None),
            ]

        async def gallery_gids(self, gallery_ids):
            return {10: 100, 11: 101}

        async def replacement_chain_pairs(self, pairs):
            return {(100, 200), (101, 200)}

    finalized = []

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_finalize, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_finalize, "finalize_gallery_update", fake_finalize)

    try:
        done = await finalize_updates_for_new_gid(200)
    finally:
        app_state.session_factory = orig_factory

    assert done == 2
    assert finalized == [10, 11]


async def test_finalize_updates_for_new_gid_keeps_ambiguous_pending(monkeypatch):
    """Several local galleries, no official link: delete nothing, stay pending."""
    parked = []

    class FakeRepo:
        def __init__(self, session):
            pass

        async def actionable_by_new_gid(self, new_gid):
            return [
                SimpleNamespace(id=1, gallery_id=10, status="downloading", confirmed_at=None),
                SimpleNamespace(id=2, gallery_id=11, status="pending", confirmed_at=None),
            ]

        async def gallery_gids(self, gallery_ids):
            return {10: 100, 11: 101}

        async def replacement_chain_pairs(self, pairs):
            return set()

        async def mark_ambiguous(self, ids, error):
            parked.append((list(ids), error))
            return len(ids)

    finalized = []

    async def fake_finalize(row):
        finalized.append(row.gallery_id)

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_finalize, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_finalize, "finalize_gallery_update", fake_finalize)

    try:
        done = await finalize_updates_for_new_gid(200)
    finally:
        app_state.session_factory = orig_factory

    assert done == 0
    assert finalized == []
    assert parked == [([1, 2], "ambiguous: 2 local galleries match")]


# --- API surface ------------------------------------------------------------


async def test_finalize_loop_marks_removed_task_failed(monkeypatch):
    """A downloading update whose task row vanished must not stay stuck.

    Regression: the loop used to ``continue`` on ``task is None``, so an
    update whose download task was deleted (downloads page) stayed
    ``downloading`` forever.
    """
    marked = []

    class FakeRow:
        id = 99
        download_task_id = 555  # task was deleted
        status = "downloading"

    class FakeRepo:
        def __init__(self, session):
            pass

        async def downloading(self):
            return [FakeRow()]

        async def mark_failed(self, update_id, error):
            marked.append((update_id, error))
            return True

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def get(self, model, task_id):
            return None  # the download task no longer exists

    sleeps = {"n": 0}

    async def fake_sleep(_):
        sleeps["n"] += 1
        if sleeps["n"] > 1:
            raise RuntimeError("stop-loop")

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_finalize, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_finalize.asyncio, "sleep", fake_sleep)

    try:
        with pytest.raises(RuntimeError, match="stop-loop"):
            await gallery_updates_finalize_loop()
    finally:
        app_state.session_factory = orig_factory

    assert marked == [(99, "download task removed")]


async def test_updates_status_reports_counts(monkeypatch):
    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status=None):
            counts = {"pending": 3, "downloading": 1, "failed": 2, "ignored": 5}
            return counts.get(status, 0), []

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_router, "GalleryUpdatesRepository", FakeRepo)
    tm = app_state.task_manager
    tm.gallery_updates_state["last_detected_at"] = "2026-01-01T00:00:00+00:00"
    tm.gallery_updates_state["found"] = 3

    try:
        body = await updates_router.gallery_updates_status()
    finally:
        app_state.session_factory = orig_factory

    assert body["counts"]["pending"] == 3
    assert body["counts"]["ignored"] == 5
    assert body["detecting"] is False
    assert body["last_found"] == 3


async def test_updates_list_shapes_rows(monkeypatch):
    row = SimpleNamespace(
        id=9,
        gallery_id=12,
        old_gid=100,
        new_gid=200,
        title="Old title",
        favcat=3,
        status="pending",
        error_message=None,
        detected_at=SimpleNamespace(isoformat=lambda: "2026-01-01T00:00:00"),
        updated_at=SimpleNamespace(isoformat=lambda: "2026-01-01T00:00:01"),
    )

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status=None):
            return 1, [row]

        async def match_evidence(self, rows):
            return {}

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class FakeFavRepo:
        def __init__(self, session):
            pass

        async def category_names(self, favcats):
            return {3: "Wonderful"}

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_router, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_router, "FavoritesRepository", FakeFavRepo)

    try:
        body = await updates_router.gallery_updates_list(page=1, page_size=24, state="active")
    finally:
        app_state.session_factory = orig_factory

    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == 9 and item["old_gid"] == 100 and item["new_gid"] == 200
    assert item["favcat_name"] == "Wonderful"
    assert item["cover_url"] == "/api/galleries/12/thumb/0"
    # Evidence keys are always present, even without lookup data.
    for key in (
        "match_source",
        "new_title",
        "old_page_count",
        "new_page_count",
        "ambiguous",
    ):
        assert key in item
    assert item["match_source"] == "title"
    assert item["ambiguous"] is False


async def test_match_evidence_merges_chain_title_and_page_counts():
    from galleryvault.db.models import GalleryUpdate

    class _EvidenceSession:
        async def execute(self, stmt):
            # Every statement must be valid PostgreSQL SQL.
            stmt.compile(dialect=postgresql.dialect())
            sql = str(stmt)
            if "favorite_items" in sql:
                return _Res([(2001, "New Alpha (favorite)")])
            if "gallery_metadata.parent_gid" in sql:
                return _Res([(2001, 1001)])
            if "gallery_metadata.file_count" in sql:
                return _Res([(2001, "Cached Alpha", 24)])
            if "count(" in sql.lower() and "gallery_updates" in sql:
                return _Res([(2001, 2)])
            if "galleries.id" in sql:
                return _Res([(11, 18)])
            if "galleries.gid" in sql:
                return _Res([])
            raise AssertionError(f"unexpected statement: {sql}")

    rows = [
        GalleryUpdate(
            id=1,
            gallery_id=11,
            old_gid=1001,
            new_gid=2001,
            new_token="tok",
            title="Old Alpha",
            favcat=0,
        ),
        GalleryUpdate(
            id=2,
            gallery_id=12,
            old_gid=1002,
            new_gid=2001,
            new_token="tok",
            title="Old Beta",
            favcat=0,
        ),
    ]
    evidence = await GalleryUpdatesRepository(_EvidenceSession()).match_evidence(rows)

    first = evidence[1]
    assert first["match_source"] == "parent_chain"
    assert first["new_title"] == "New Alpha (favorite)"
    assert first["old_page_count"] == 18
    assert first["new_page_count"] == 24
    assert first["ambiguous"] is True
    assert first["ambiguous_count"] == 2

    second = evidence[2]
    assert second["match_source"] == "title"
    assert second["old_page_count"] is None
    assert second["ambiguous"] is True


async def test_updates_list_exposes_match_evidence(monkeypatch):
    def row(update_id, gallery_id, old_gid, new_gid, title):
        return SimpleNamespace(
            id=update_id,
            gallery_id=gallery_id,
            old_gid=old_gid,
            new_gid=new_gid,
            title=title,
            favcat=0,
            status="pending",
            error_message=None,
            detected_at=None,
            updated_at=None,
        )

    rows = [
        row(1, 11, 1001, 2001, "Old Alpha"),
        row(2, 12, 1002, 2002, "Old Beta"),
    ]

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_page(self, page, page_size, status=None):
            return 2, rows

        async def match_evidence(self, items):
            return {
                1: {
                    "match_source": "parent_chain",
                    "new_title": "New Alpha",
                    "old_page_count": 18,
                    "new_page_count": 24,
                    "ambiguous": False,
                    "ambiguous_count": 1,
                },
                2: {
                    "match_source": "title",
                    "new_title": "New Beta",
                    "old_page_count": 12,
                    "new_page_count": None,
                    "ambiguous": True,
                    "ambiguous_count": 2,
                },
            }

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class FakeFavRepo:
        def __init__(self, session):
            pass

        async def category_names(self, favcats):
            return {}

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_router, "GalleryUpdatesRepository", FakeRepo)
    monkeypatch.setattr(updates_router, "FavoritesRepository", FakeFavRepo)

    try:
        body = await updates_router.gallery_updates_list(page=1, page_size=24, state="active")
    finally:
        app_state.session_factory = orig_factory

    first, second = body["items"]
    assert first["match_source"] == "parent_chain"
    assert first["new_title"] == "New Alpha"
    assert first["old_page_count"] == 18
    assert first["new_page_count"] == 24
    assert first["ambiguous"] is False
    assert second["match_source"] == "title"
    assert second["new_title"] == "New Beta"
    assert second["old_page_count"] == 12
    assert second["new_page_count"] is None
    assert second["ambiguous"] is True
    assert second["ambiguous_count"] == 2


async def test_updates_scan_spawns_detect(monkeypatch):
    spawned = []

    def fake_spawn(coro, op):
        spawned.append(op)
        coro.close()

    monkeypatch.setattr(updates_router, "spawn_task", fake_spawn)

    body = await updates_router.gallery_updates_scan()

    assert body == {"status": "started"}
    assert "gallery update" in spawned[0]


async def test_updates_ignore_marks_ignored(monkeypatch):
    class FakeRepo:
        def __init__(self, session):
            pass

        async def mark_ignored(self, ids):
            return len(ids)

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_router, "GalleryUpdatesRepository", FakeRepo)

    try:
        body = await updates_router.gallery_updates_ignore(updates_router.UpdateIdsRequest(ids=[1, 2]))
    finally:
        app_state.session_factory = orig_factory

    assert body == {"ignored": 2}


async def test_updates_delete_deletes_rows(monkeypatch):
    class FakeRepo:
        def __init__(self, session):
            pass

        async def delete_many(self, ids):
            return len(ids)

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Sess()
    monkeypatch.setattr(updates_router, "GalleryUpdatesRepository", FakeRepo)

    try:
        body = await updates_router.gallery_updates_delete(updates_router.UpdateIdsRequest(ids=[1, 2]))
    finally:
        app_state.session_factory = orig_factory

    assert body == {"deleted": 2}


async def test_favcats_for_gid_with_update_fallback(monkeypatch):
    from galleryvault.db.repository import FavoritesRepository

    class FakeSession:
        async def scalars(self, stmt):
            sql = str(stmt).lower()
            if "gallery_updates" in sql:
                return _Res([6])
            return _Res([])

    repo = FavoritesRepository(FakeSession())
    favcats = await repo.favcats_for_gid(100, gallery_id=1)
    assert favcats == [6]


@pytest.mark.asyncio
async def test_finalize_gallery_update_migrates_metadata_and_deletes_old(monkeypatch):
    from types import SimpleNamespace

    from galleryvault.db.models import Gallery, GalleryUpdate
    from galleryvault.db.repository import GalleryRepository
    from galleryvault.services.updates_worker import finalize_gallery_update

    old_gal = Gallery(
        id=10,
        gid=100,
        title="Old",
        storage_path=None,
        local_rating=5,
        local_note="Awesome note",
        category="Manga",
    )
    new_gal = Gallery(
        id=20,
        gid=200,
        title="New",
        page_count=5,
        storage_path=None,
        local_rating=None,
        local_note=None,
        category=None,
        expunged=False,
        trashed=False,
    )
    update_row = GalleryUpdate(
        id=1,
        gallery_id=10,
        old_gid=100,
        new_gid=200,
        new_token="tok",
        title="Title",
        favcat=1,
        status="downloading",
    )

    deleted = []

    class FakeSession:
        def __init__(self):
            self.begun = False
            self.committed = False
            self.rolled_back = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

        async def get(self, model, pk, **options):
            if model is Gallery and pk == 10:
                return old_gal
            if model is GalleryUpdate and pk == 1:
                return update_row
            return None

        async def scalar(self, stmt):
            sql = str(stmt).lower()
            if "where galleries.gid = :gid_1" in sql or "galleries" in sql:
                return new_gal
            if "gallery_updates" in sql:
                return update_row
            return None

        async def execute(self, stmt):
            return _Res([(200, 100)])

        async def scalars(self, stmt):
            class _Rows(list):
                def all(self):
                    return list(self)

            return _Rows()

        async def delete(self, obj):
            deleted.append(obj)

    transfer_calls: list[tuple] = []

    async def _spy_transfer(self, *args, **kwargs):
        transfer_calls.append(args)
        return {}

    monkeypatch.setattr(
        GalleryRepository, "transfer_user_data", _spy_transfer, raising=False
    )

    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: FakeSession()
    try:
        ref = SimpleNamespace(id=1, gallery_id=10, new_gid=200)
        await finalize_gallery_update(ref)
    finally:
        app_state.session_factory = orig_factory

    # T3.1: user data moves to the new gallery id before the old row is dropped.
    assert transfer_calls == [(10, 20, 100, 200)]
    # Check that metadata transferred to new_gal
    assert new_gal.local_rating == 5
    assert new_gal.local_note == "Awesome note"
    assert new_gal.category == "Manga"
    assert new_gal.page_count == 5
    # Check that old gallery was marked for deletion
    assert old_gal in deleted
    # Check that update_row status was completed
    assert update_row.status == "completed"


@pytest.mark.asyncio
async def test_finalize_gallery_update_rolls_back_and_resets_downloading_on_failure():
    from types import SimpleNamespace

    from galleryvault.db.models import Gallery, GalleryUpdate
    from galleryvault.services.updates_worker import finalize_gallery_update

    old_gal = Gallery(id=10, gid=100, title="Old", storage_path=None)
    update_row = GalleryUpdate(
        id=1,
        gallery_id=10,
        old_gid=100,
        new_gid=200,
        new_token="tok",
        title="Title",
        favcat=1,
        status="failed",
    )

    class FailingSession:
        def __init__(self, should_fail=True):
            self.should_fail = should_fail

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

        async def get(self, model, pk, **options):
            if model is Gallery:
                if self.should_fail:
                    raise RuntimeError("DB connection dropped")
                return old_gal
            if model is GalleryUpdate and pk == 1:
                return update_row
            return None

        async def scalar(self, stmt):
            return None

        async def delete(self, obj):
            pass

    call_count = 0

    def session_provider():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return FailingSession(should_fail=True)
        return FailingSession(should_fail=False)

    orig_factory = app_state.session_factory
    app_state.session_factory = session_provider
    try:
        ref = SimpleNamespace(id=1, gallery_id=10, new_gid=200)
        with pytest.raises(RuntimeError, match="DB connection dropped"):
            await finalize_gallery_update(ref)
    finally:
        app_state.session_factory = orig_factory

    # Status must be reset to downloading for automatic retry
    assert update_row.status == "downloading"
    assert "DB connection dropped" in (update_row.error_message or "")
