from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from test_series_plan import add_galleries, add_series, snapshot, throwaway_database

from galleryvault.app.routers.series import (
    SeriesCloudItemsRequest,
    SeriesCreateRequest,
    SeriesItemsRequest,
    add_series_cloud_items,
    create_series,
    delete_series,
    get_series_cloud_candidates,
    list_series,
    rebuild_series,
    remove_series_cloud_items,
    remove_series_items,
    rename_series,
)
from galleryvault.db.models import (
    FavoriteItem,
    Gallery,
    GalleryTag,
    Series,
    SeriesCloudItem,
    SeriesExclusion,
    Tag,
)
from galleryvault.db.repositories.series import SeriesRepository
from galleryvault.services.series import (
    GalleryFeatures,
    calculate_series_score,
    compute_cluster_match_key,
    compute_match_key,
    compute_series_key,
    determine_group_name,
    rebuild_series_groups,
)


def test_compute_series_key_and_match_key() -> None:
    # 1. Trailing numbers stripped; core and artist extraction
    assert compute_series_key("[Artist] Long Series Title 01", None) == "longseriestitle"
    assert compute_series_key("[Artist] Long Series Title 2", None) == "longseriestitle"
    assert compute_series_key(None, "[Artist] Long Series Title 123") == "longseriestitle"

    # Match key formatting: s::{artist}::{core}
    key1 = compute_match_key("[Artist] Long Series Title 01", None)
    key2 = compute_match_key("[Artist] Long Series Title 02", None)
    assert key1 == key2
    assert key1 == "s::artist::longseriestitle"

    # len(core) < 6 should not form a match key
    assert compute_match_key("[Artist] Abc 1", None) is None
    assert compute_match_key("Short 1", None) is None

    # 反例 1: 理想の妹6 与 理想の妹催眠編 → s::天凪青磁::理想の妹，成组
    # 前导 (C93) 不是作者；[INS-mode(天凪青磁)] 作者为天凪青磁
    k_imouto1 = compute_match_key("(C93) [INS-mode(天凪青磁)] 理想の妹6", None)
    k_imouto2 = compute_match_key("(C93) [INS-mode(天凪青磁)] 理想の妹催眠編", None)
    assert k_imouto1 == "s::天凪青磁::理想の妹"
    assert k_imouto2 == "s::天凪青磁::理想の妹"
    assert k_imouto1 == k_imouto2

    # 反例 2: 落难少女4/5 → s::::落难少女，成组 (找不到作者 artist="")
    k_girl4 = compute_match_key("落难少女4", None)
    k_girl5 = compute_match_key("落难少女5", None)
    assert k_girl4 == "s::::落难少女"
    assert k_girl5 == "s::::落难少女"
    assert k_girl4 == k_girl5

    # 反例 3: exodus626 那本 → s::exodus626::落难山村的少女，与落难少女不成组
    k_exodus = compute_match_key("exodus626 - 落难山村的少女", None)
    assert k_exodus == "s::exodus626::落难山村的少女"
    assert k_exodus != k_girl4

    # 噪声括号整段删：动态压缩版/动态版/无修/無修正/AI Generated/DL版
    k_noise1 = compute_match_key("[Artist] Long Series Title 01 [DL版]", None)
    k_noise2 = compute_match_key("[Artist] Long Series Title 01 (無修正)", None)
    k_noise3 = compute_match_key("[Artist] Long Series Title 01 【无修】", None)
    k_noise4 = compute_match_key("[Artist] Long Series Title 01 [AI Generated]", None)
    k_noise5 = compute_match_key("[Artist] Long Series Title 01 [动态版]", None)
    k_noise6 = compute_match_key("[Artist] Long Series Title 01 [动态压缩版]", None)
    for kn in (k_noise1, k_noise2, k_noise3, k_noise4, k_noise5, k_noise6):
        assert kn == "s::artist::longseriestitle"

    # 末尾副标题词：前編/後編/中編/完結編/上巻/下巻
    assert compute_match_key("[Circle (Artist)] Epic Story 前編", None) == "s::artist::epicstory"
    assert compute_match_key("[Circle (Artist)] Epic Story 後編", None) == "s::artist::epicstory"
    assert compute_match_key("[Circle (Artist)] Epic Story 中編", None) == "s::artist::epicstory"
    assert compute_match_key("[Circle (Artist)] Epic Story 完結編", None) == "s::artist::epicstory"
    assert compute_match_key("[Circle (Artist)] Epic Story 上巻", None) == "s::artist::epicstory"
    assert compute_match_key("[Circle (Artist)] Epic Story 下巻", None) == "s::artist::epicstory"

    # 不删书名内部其它数字
    assert compute_match_key("落难山村的少女", None) == "s::::落难山村的少女"
    assert compute_match_key("[Artist] Title 3 with internal 4 number 01", None) == "s::artist::title3withinternal4number"

    # 内层若是 C\d+ 则跳过再找
    k_c_skip = compute_match_key("[C93] [Circle (Artist)] Long Series Title 01", None)
    assert k_c_skip == "s::artist::longseriestitle"


def test_determine_group_name() -> None:
    g1 = MagicMock(spec=Gallery, title="[Circle (Artist)] Long Series Title Vol. 1", title_jpn=None)
    g2 = MagicMock(spec=Gallery, title="[Circle (Artist)] Long Series Title 2", title_jpn="Long Series Title")
    # Shortest is "Long Series Title"
    assert determine_group_name([g1, g2]) == "Long Series Title"

    g3 = MagicMock(spec=Gallery, title="[Circle] Work 01", title_jpn=None)
    g4 = MagicMock(spec=Gallery, title="[Circle] Work 02", title_jpn=None)
    assert determine_group_name([g3, g4]) == "[Circle] Work"


def test_calculate_series_score_and_clustering() -> None:
    # 1. 验收反例 1: 理想の妹6 与 催眠編 仍并
    # 天凪青磁 (+30), exact core 理想の妹 (+35) -> 65 >= 50, can_edge=True
    g_im1 = MagicMock(spec=Gallery, id=1, title="(C93) [INS-mode(天凪青磁)] 理想の妹6", title_jpn=None)
    g_im2 = MagicMock(spec=Gallery, id=2, title="(C93) [INS-mode(天凪青磁)] 理想の妹催眠編", title_jpn=None)
    f_im1 = GalleryFeatures(g_im1)
    f_im2 = GalleryFeatures(g_im2)
    score_im, edge_im = calculate_series_score(f_im1, f_im2)
    assert score_im == 65
    assert edge_im is True

    # 2. 验收反例 2: 落难少女4/5 仍并
    # 双方无作者 (+20), exact core 落难少女 (+35) -> 55 >= 50, can_edge=True
    g_girl4 = MagicMock(spec=Gallery, id=3, title="落难少女4", title_jpn=None)
    g_girl5 = MagicMock(spec=Gallery, id=4, title="落难少女5", title_jpn=None)
    f_girl4 = GalleryFeatures(g_girl4)
    f_girl5 = GalleryFeatures(g_girl5)
    score_girl, edge_girl = calculate_series_score(f_girl4, f_girl5)
    assert score_girl == 55
    assert edge_girl is True

    # 3. 验收反例 3: exodus626 落难山村的少女 vs 落难少女 默认不并
    # 一方有作者一方无 (+20), core 无精确或真前缀关系 (+0) -> 20 < 50, can_edge=False
    g_exodus = MagicMock(spec=Gallery, id=5, title="exodus626 - 落难山村的少女", title_jpn=None)
    f_exodus = GalleryFeatures(g_exodus)
    score_ex, edge_ex = calculate_series_score(f_exodus, f_girl4)
    assert score_ex == 20
    assert edge_ex is False

    # 4. 同作者 + 真前缀可并
    # 同作者 (+30) + 真前缀 (+20) -> 50 >= 50, can_edge=True
    g_pref1 = MagicMock(spec=Gallery, id=6, title="[Artist] Epic Story 1", title_jpn=None)
    g_pref2 = MagicMock(spec=Gallery, id=7, title="[Artist] Epic Story After Story 1", title_jpn=None)
    f_pref1 = GalleryFeatures(g_pref1)
    f_pref2 = GalleryFeatures(g_pref2)
    score_pref, edge_pref = calculate_series_score(f_pref1, f_pref2)
    assert score_pref == 50
    assert edge_pref is True

    # 5. 不同作者 + 仅标题弱相似（例如 exact core 或真前缀）不并
    # 双方有作者但无交集 (+0), exact core (+35) -> 35 < 50, can_edge=False
    g_diff_art1 = MagicMock(spec=Gallery, id=8, title="[ArtistA] Long Series Title 01", title_jpn=None)
    g_diff_art2 = MagicMock(spec=Gallery, id=9, title="[ArtistB] Long Series Title 01", title_jpn=None)
    f_da1 = GalleryFeatures(g_diff_art1)
    f_da2 = GalleryFeatures(g_diff_art2)
    score_da, edge_da = calculate_series_score(f_da1, f_da2)
    assert score_da == 35
    assert edge_da is False

    # 不同作者 + 真前缀：无同作者/同社团，真前缀不得分 -> 0, can_edge=False
    g_diff_pref = MagicMock(spec=Gallery, id=10, title="[ArtistB] Long Series Title Sequel 01", title_jpn=None)
    f_dp = GalleryFeatures(g_diff_pref)
    score_dp, edge_dp = calculate_series_score(f_da1, f_dp)
    assert score_dp == 0
    assert edge_dp is False

    # 6. 无作者/社团 + 仅真前缀：无作者/社团的前缀边禁止，不得前缀分 -> 20 < 50, can_edge=False
    g_no_art_pref1 = MagicMock(spec=Gallery, id=11, title="Mystery Quest First Chapter", title_jpn=None)
    g_no_art_pref2 = MagicMock(spec=Gallery, id=12, title="Mystery Quest First Chapter Extra", title_jpn=None)
    f_nap1 = GalleryFeatures(g_no_art_pref1)
    f_nap2 = GalleryFeatures(g_no_art_pref2)
    score_nap, edge_nap = calculate_series_score(f_nap1, f_nap2)
    assert score_nap == 20
    assert edge_nap is False

    # 7. Long Series Title 01/02 仍成组；短 core 无标题分
    # Long Series Title 01 vs 02 -> 同作者 (+30) + exact core (+35) = 65 >= 50, can_edge=True
    g_long1 = MagicMock(spec=Gallery, id=13, title="[Artist] Long Series Title 01", title_jpn=None)
    g_long2 = MagicMock(spec=Gallery, id=14, title="[Artist] Long Series Title 02", title_jpn=None)
    f_long1 = GalleryFeatures(g_long1)
    f_long2 = GalleryFeatures(g_long2)
    score_long, edge_long = calculate_series_score(f_long1, f_long2)
    assert score_long == 65
    assert edge_long is True

    # 短 core (长度 < 6) 无标题分 -> 30 < 50, can_edge=False
    g_short1 = MagicMock(spec=Gallery, id=15, title="[Artist] Abc 1", title_jpn=None)
    g_short2 = MagicMock(spec=Gallery, id=16, title="[Artist] Abc 2", title_jpn=None)
    f_short1 = GalleryFeatures(g_short1)
    f_short2 = GalleryFeatures(g_short2)
    score_short, edge_short = calculate_series_score(f_short1, f_short2)
    assert score_short == 30
    assert edge_short is False

    # 8. 系列标签 (40 / 8)、group (20)、parody (15，停用词过滤)
    # 双方均有 other:multi-work series (+40) + 同作者 (+30) = 70
    g_tag1 = MagicMock(spec=Gallery, id=17, title="[Artist] Epic Tale 01", title_jpn=None)
    g_tag2 = MagicMock(spec=Gallery, id=18, title="[Artist] Epic Tale 02", title_jpn=None)
    f_tag1 = GalleryFeatures(g_tag1, [("other", "multi-work series"), ("group", "CircleX"), ("parody", "Fate")])
    f_tag2 = GalleryFeatures(g_tag2, [("other", "multi-work series"), ("group", "CircleX"), ("parody", "Fate")])
    # other(40) + artist(30) + group(20) + parody(15) + exact(35) = 140
    score_all, edge_all = calculate_series_score(f_tag1, f_tag2)
    assert score_all == 140
    assert edge_all is True

    # 停用词过滤：original / オリジナル / western / misc 不得分
    f_stop1 = GalleryFeatures(g_tag1, [("parody", "original"), ("parody", "misc")])
    f_stop2 = GalleryFeatures(g_tag2, [("parody", "original"), ("parody", "western")])
    assert len(f_stop1.parodies) == 0
    assert len(f_stop2.parodies) == 0


def test_compute_cluster_match_key() -> None:
    g1 = MagicMock(spec=Gallery, id=1, title="[Artist] Long Series Title 01", title_jpn=None)
    g2 = MagicMock(spec=Gallery, id=2, title="[Artist] Long Series Title Sequel", title_jpn=None)
    f1 = GalleryFeatures(g1)
    f2 = GalleryFeatures(g2)
    # 众数作者 artist, 最短 core longseriestitle
    mk = compute_cluster_match_key([f1, f2])
    assert mk == "s::artist::longseriestitle"

    # 无作者情况：落难少女
    g3 = MagicMock(spec=Gallery, id=3, title="落难少女4", title_jpn=None)
    g4 = MagicMock(spec=Gallery, id=4, title="落难少女5", title_jpn=None)
    f3 = GalleryFeatures(g3)
    f4 = GalleryFeatures(g4)
    mk_no_art = compute_cluster_match_key([f3, f4])
    assert mk_no_art == "s::::落难少女"


class _Rows:
    def __init__(self, rows=None, rowcount=0):
        self.rows = rows or []
        self.rowcount = rowcount

    def all(self):
        return self.rows


class _FakeSession:
    def __init__(self):
        self.sql = []
        self.added = []

    def _compile(self, statement) -> str:
        sql = str(
            statement.compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        self.sql.append(sql)
        return sql

    async def execute(self, statement):
        self._compile(statement)
        return _Rows(rowcount=1)

    async def scalars(self, statement):
        self._compile(statement)
        return _Rows([10, 20])

    async def scalar(self, statement):
        self._compile(statement)

    async def get(self, model, ident):
        if model is Series:
            return Series(id=ident, name="Existing Series", match_key=None, name_manual=False)
        return None

    def add(self, obj):
        obj.id = 1
        self.added.append(obj)

    async def flush(self):
        pass

    async def delete(self, obj):
        pass


@pytest.mark.asyncio
async def test_series_repository_statements_on_the_database() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(factory, {1: "One", 2: "Two"})
        async with factory() as session, session.begin():
            repo = SeriesRepository(session)
            row = await repo.create("New Series", match_key="s::a::newseries")
            session.add(SeriesExclusion(gallery_id=g[1]))
            await session.flush()

            # Unknown ids are skipped; adding by hand lifts the exclusion.
            assert await repo.add_items(row.id, [g[1], g[2], 999_999]) == 2
            assert (await session.scalars(select(SeriesExclusion))).all() == []
            assert await repo.get_auto_series_members([row.id]) == {
                row.id: {g[1]: "manual", g[2]: "manual"}
            }

            assert await repo.remove_items(row.id, [g[1], 999_999]) == 1
            assert await repo.get_removals() == {(row.id, 1001)}
            assert (await session.scalars(select(SeriesExclusion))).all() == []
            assert [c.id for c in await repo.get_rebuild_candidate_galleries()] == [
                g[1],
                g[2],
            ]

            renamed = await repo.rename(row.id, "Updated Name")
            assert renamed is not None and renamed.name_manual is True
            assert [a.id for a in await repo.get_auto_series()] == [row.id]

            tag = Tag(namespace="artist", name="someone")
            session.add(tag)
            await session.flush()
            session.add(GalleryTag(gallery_id=g[2], tag_id=tag.id))
            await session.flush()
            assert await repo.get_tags_for_galleries([g[1], g[2]]) == {
                g[2]: [("artist", "someone")]
            }

            # Manual members are not the rebuild's to clear; automatic ones are.
            await repo.insert_items(
                [{"series_id": row.id, "gallery_id": g[1], "source": "auto"}]
            )
            await repo.clear_auto_series_items([row.id])
            assert await repo.get_auto_series_members([row.id]) == {
                row.id: {g[2]: "manual"}
            }

            assert await repo.delete_series(row.id) is True
            assert await repo.delete_series(row.id) is False


@pytest.mark.asyncio
async def test_rebuild_series_groups_logic() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Artist] Amazing Adventure 1",
                2: "[Artist] Amazing Adventure 2",
                3: "[SoloArtist] Solitary Work 1",
            },
        )

        res = await rebuild_series_groups(factory)

        assert (res["created"], res["merged"]) == (1, 2)
        state = await snapshot(factory)
        assert list(state) == ["[Artist] Amazing Adventure"]
        _, match_key, stored, _ = state["[Artist] Amazing Adventure"]
        assert match_key == "s::artist::amazingadventure"
        assert stored == {g[1]: "auto", g[2]: "auto"}


@pytest.mark.asyncio
async def test_rebuild_series_groups_name_manual_and_empty_cleanup() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Artist] New Adventure {n}" for n in (1, 2)}
        )
        renamed = await add_series(
            factory,
            "My Custom Renamed Series",
            "s::artist::oldkey",
            {g[1]: "auto", g[2]: "auto"},
            name_manual=True,
        )
        await add_series(factory, "Old Empty Series", "s::artist::obsoletekey", {})

        res = await rebuild_series_groups(factory)

        # Reused through member overlap: new key, custom name kept.  The empty
        # unnamed series goes away.
        assert (res["created"], res["merged"]) == (0, 2)
        assert await snapshot(factory) == {
            "My Custom Renamed Series": (
                renamed,
                "s::artist::newadventure",
                {g[1]: "auto", g[2]: "auto"},
                [],
            )
        }


@pytest.mark.asyncio
async def test_series_router_endpoints(monkeypatch) -> None:
    from galleryvault.app.routers import series as series_mod

    g = MagicMock(spec=Gallery, id=1, gid=100, token="tok", title="Title 1", category="manga", page_count=10)
    s = Series(id=5, name="My Series", match_key=None, name_manual=True, created_at=None)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_all(self):
            return [(s, 1, [g])]

        async def list_paged(self, page=1, page_size=25, show_all=False):
            return [(s, 1, [g])], 1

        async def get(self, sid):
            return s if sid == 5 else None

        async def get_with_galleries(self, sid):
            return (s, [g]) if sid == 5 else None

        async def create(self, name, match_key=None, name_manual=False):
            return Series(id=6, name=name, match_key=match_key, name_manual=name_manual, created_at=None)

        async def rename(self, sid, name):
            if sid == 5:
                s.name = name
                s.name_manual = True
                return s
            return None

        async def delete_series(self, sid):
            return sid == 5

        async def add_items(self, sid, gids, source="manual"):
            return len(gids)

        async def remove_items(self, sid, gids):
            return len(gids)

    class FakeSession:
        def begin(self):
            class Ctx:
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *args):
                    pass
            return Ctx()

    async def fake_get_session():
        yield FakeSession()

    class FakeGalleryRepo:
        def __init__(self, session):
            pass

        async def tags_for_galleries(self, gids):
            return {gid: [("artist", "tanaka")] for gid in gids}

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)
    monkeypatch.setattr(series_mod, "GalleryRepository", FakeGalleryRepo)
    monkeypatch.setattr(series_mod, "display_title", lambda x: getattr(x, "title", ""))

    # 1. GET /api/series
    res = await list_series()
    assert len(res["items"]) == 1
    assert res["items"][0]["name"] == "My Series"
    assert len(res["items"][0]["galleries"]) == 1
    assert res["total"] == 1
    assert res["page"] == 1
    assert res["page_size"] == 25

    # 1b. GET /api/series with query params
    res_paged = await list_series(page=2, page_size=10, show_all=1)
    assert res_paged["total"] == 1
    assert res_paged["page"] == 2
    assert res_paged["page_size"] == 10

    # 3. POST /api/series
    c_res = await create_series(SeriesCreateRequest(name="New Manual Series"))
    assert c_res["name"] == "New Manual Series"

    # POST 422 if empty
    with pytest.raises(HTTPException) as exc:
        await create_series(SeriesCreateRequest(name="   "))
    assert exc.value.status_code == 422

    # 4. PATCH /api/series/5
    r_res = await rename_series(5, SeriesCreateRequest(name="Renamed"))
    assert r_res["name"] == "Renamed"
    assert r_res["name_manual"] is True

    # 5. DELETE /api/series/5
    d_res = await delete_series(5)
    assert d_res["deleted"] is True

    # 6. POST /api/series/rebuild
    with patch("galleryvault.app.routers.series.rebuild_series_groups", AsyncMock(return_value={"created": 1, "merged": 0})):
        reb_res = await rebuild_series()
        assert reb_res["rebuilt"] is True
        assert reb_res["created"] == 1
        # verify task was recorded in task manager history
        from galleryvault.app.dependencies import get_task_manager
        tm = get_task_manager()
        assert any(item.get("task") == "series-rebuild" for item in tm.task_history)


def test_series_acceptance_constraints() -> None:
    from pathlib import Path

    from galleryvault.app.routers.galleries import CATEGORIES

    # 1. CATEGORIES not modified; series does not enter EH CATEGORIES
    assert "series" not in CATEGORIES
    assert "series" not in [c.lower() for c in CATEGORIES]

    # 2. The Vue SPA still exposes the series page: router entry and shell nav
    #    link (post-cutover Vue layout under frontend/src).
    root = Path(__file__).resolve().parents[2]
    frontend_dir = root / "frontend"
    if frontend_dir.exists():
        import json
        import re

        routes_ts = (frontend_dir / "src" / "router" / "routes.ts").read_text(encoding="utf-8")
        assert re.search(r'path:\s*"series"', routes_ts)
        assert re.search(r'name:\s*"series"', routes_ts)

        nav_ts = (frontend_dir / "src" / "components" / "shell" / "navigation.ts").read_text(
            encoding="utf-8"
        )
        # Nav items live in navigation.ts now; tolerate extra fields on the item object.
        assert re.search(
            r'\bto:\s*"/series",[^}]*\blabelKey:\s*"app\.nav\.series"',
            nav_ts,
        ), "series nav item missing /series or app.nav.series"

        # 3. Check locales
        zh = json.loads(
            (frontend_dir / "src" / "locales" / "zh" / "legacy.json").read_text(encoding="utf-8")
        )
        en = json.loads(
            (frontend_dir / "src" / "locales" / "en" / "legacy.json").read_text(encoding="utf-8")
        )
        assert zh["series"] == "系列作品"
        assert en["series"] == "Series"
        assert "seriesTitle" in zh
        assert "seriesTitle" in en


def test_strip_leading_events_and_ts_akira_grouping() -> None:
    # 生产 TSあきら君の性生活 7 本：含展会前缀 (C97)/(C99)/(秋葉原超同人祭)/(AC2)/(GW超同人祭)
    titles = [
        "(C97) [きのこのみ (konomi)] TSあきら君の性生活",
        "(C99) [きのこのみ (konomi)] TSあきら君の性生活2",
        "(秋葉原超同人祭) [きのこのみ (konomi)] TSあきら君の性生活3",
        "(AC2) [きのこのみ (konomi)] TSあきら君の性生活4",
        "(GW超同人祭) [きのこのみ (konomi)] TSあきら君の性生活5",
        "[きのこのみ (konomi)] TSあきら君の性生活6",
        "[きのこのみ (konomi)] TSあきら君の性生活7",
    ]
    feats = []
    for i, t in enumerate(titles, start=1):
        g = MagicMock(spec=Gallery, id=i, title=t, title_jpn=None)
        f = GalleryFeatures(g)
        feats.append(f)
        # 验证作者抽取与 core：活动名不能是 core，作者仍从 [社团(作者)] 提取
        assert f.parsed_artist == "konomi"
        assert f.core == "tsあきら君の性生活"

    # 验证两两打分连边
    for i in range(len(feats)):
        for j in range(i + 1, len(feats)):
            score, can_edge = calculate_series_score(feats[i], feats[j])
            assert score >= 50
            assert can_edge is True

    # 验证 cluster match_key
    mk = compute_cluster_match_key(feats)
    assert mk == "s::konomi::tsあきら君の性生活"
    assert "秋葉原" not in mk and "超同人祭" not in mk and "ac2" not in mk


@pytest.mark.asyncio
async def test_series_repository_list_paged_filtering() -> None:
    session = _FakeSession()
    repo = SeriesRepository(session)

    # list_paged show_all=False
    session.sql.clear()
    await repo.list_paged(page=1, page_size=25, show_all=False)
    # verify doujinshi/manga filtering query executed
    assert any("doujinshi" in s.lower() and "manga" in s.lower() for s in session.sql)

    # list_paged show_all=True
    session.sql.clear()
    await repo.list_paged(page=1, page_size=25, show_all=True)
    # verify doujinshi/manga filtering is NOT applied
    assert not any("doujinshi" in s.lower() and "manga" in s.lower() for s in session.sql)


def test_series_cloud_item_model_and_scoring() -> None:
    assert SeriesCloudItem.__tablename__ == "series_cloud_items"

    # Cloud item with title and tags
    f_cloud = GalleryFeatures(
        None,
        tags=[("artist", "konata"), ("parody", "lucky star")],
        gid=12345,
        title="[Konata] Lucky Adventure 1",
        category="doujinshi",
        is_local=False,
    )
    assert f_cloud.is_local is False
    assert f_cloud.parsed_artist == "konata"
    assert f_cloud.gid == 12345
    assert f_cloud.core == "luckyadventure"

    # Local gallery with same artist and core
    g_local = MagicMock(spec=Gallery, id=99, gid=67890, title="[Konata] Lucky Adventure 2", title_jpn=None)
    f_local = GalleryFeatures(g_local, [("artist", "konata"), ("parody", "lucky star")])
    assert f_local.is_local is True
    assert f_local.core == "luckyadventure"

    # Scores together
    score, can_edge = calculate_series_score(f_cloud, f_local)
    assert score >= 50
    assert can_edge is True

    # determine_group_name handles features
    assert determine_group_name([f_cloud, f_local]) == "[Konata] Lucky Adventure"


@pytest.mark.asyncio
async def test_series_repository_cloud_methods_on_the_database() -> None:
    async with throwaway_database() as (_, factory):
        await add_galleries(factory, {1: "[Konata] Lucky Adventure 1"})
        async with factory() as session, session.begin():
            session.add_all(
                FavoriteItem(
                    gid=gid, favcat=0, title=f"Favourite {gid}", url=f"u{gid}", token="t"
                )
                for gid in (1001, 2002, 3003)
            )
            repo = SeriesRepository(session)
            row = await repo.create("Cloud", match_key="s::konata::lucky")

            await repo.insert_cloud_items([{"series_id": row.id, "gid": 1001}])
            assert (await repo.add_cloud_items_flow(row.id, [2002]))["added_cloud"] == 1
            assert await repo.get_auto_series_cloud([row.id]) == {
                row.id: {1001: "auto", 2002: "manual"}
            }
            # gid 1001 has a local gallery, so the rebuild only sees it as local;
            # 2002 was added by hand, so it stays with its series.
            candidates = await repo.get_rebuild_candidate_cloud_items()
            assert [c["gid"] for c in candidates] == [3003]


@pytest.mark.asyncio
async def test_series_cloud_items_api_serialization(monkeypatch: pytest.MonkeyPatch) -> None:
    from galleryvault.app.routers import series as series_mod
    from galleryvault.app.routers.series import _serialize_card

    # Cloud member dictionary
    cloud_item = {
        "is_local": False,
        "gallery_id": None,
        "id": None,
        "gid": 777,
        "favcat": 2,
        "token": "tok777",
        "url": "https://e-hentai.org/g/777/tok777/",
        "title": "Cloud Gallery Title",
        "category": "doujinshi",
        "page_count": 30,
        "cover_url": "https://ehgt.org/t/777.jpg",
        "tags": [{"namespace": "artist", "name": "konata", "display": "此方"}],
    }
    card = _serialize_card(cloud_item, {})
    assert card["is_local"] is False
    assert card["gallery_id"] is None
    assert card["gid"] == 777
    assert card["favcat"] == 2
    assert card["cover_url"] == "/api/favorites/cover?gid=777&token=tok777"
    assert card["page_count"] == 30

    # Cloud member without token/gid does not leak thumb and returns None
    cloud_item_no_token = dict(cloud_item, token=None)
    card_no_token = _serialize_card(cloud_item_no_token, {})
    assert card_no_token["cover_url"] is None

    # Local member mock
    g = MagicMock(spec=Gallery, id=55, gid=888, token="tok888", title="Local Title", title_jpn=None, category="manga", page_count=15, favcat=1)
    card_local = _serialize_card(g, {55: [("artist", "konata")]})
    assert card_local["is_local"] is True
    assert card_local["gallery_id"] == 55
    assert card_local["gid"] == 888
    assert card_local["favcat"] == 1
    assert card_local["cover_url"] == "/api/galleries/55/thumb/0"

    # Test list_series returns both
    s = Series(id=7, name="Mixed Series", match_key="s::konata::mixed", name_manual=False, created_at=None)

    class FakeRepoMixed:
        def __init__(self, session):
            pass

        async def list_paged(self, page=1, page_size=25, show_all=False):
            return [(s, 2, [g, cloud_item])], 1

        async def get_with_galleries(self, sid):
            return (s, [g, cloud_item]) if sid == 7 else None

    class FakeSession:
        def begin(self):
            class Ctx:
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *args):
                    pass
            return Ctx()

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepoMixed)
    monkeypatch.setattr(series_mod, "GalleryRepository", MagicMock(return_value=AsyncMock(tags_for_galleries=AsyncMock(return_value={55: [("artist", "konata")]}))))
    monkeypatch.setattr(series_mod, "display_title", lambda x: getattr(x, "title", ""))

    res = await list_series()
    assert res["total"] == 1
    item = res["items"][0]
    assert item["count"] == 2
    assert len(item["galleries"]) == 2
    assert item["galleries"][0]["is_local"] is True
    assert item["galleries"][0]["gallery_id"] == 55
    assert item["galleries"][1]["is_local"] is False
    assert item["galleries"][1]["gallery_id"] is None
    assert item["galleries"][1]["favcat"] == 2


@pytest.mark.asyncio
async def test_series_cloud_candidates_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import galleryvault.app.routers.series as series_mod

    s = Series(id=1, name="Test Series", match_key=None, name_manual=True, created_at=None)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get(self, sid):
            return s if sid == 1 else None

        async def get_cloud_candidates(self, sid, q=None, limit=50):
            return [
                {
                    "gid": 100,
                    "title": "Test Cloud 1",
                    "favcat": 0,
                    "thumb": "http://img/100.jpg",
                    "token": "t1",
                    "url": "http://g/100/t1/",
                }
            ]

    class FakeSession:
        pass

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)

    # 404
    with pytest.raises(HTTPException) as exc_info:
        await get_series_cloud_candidates(999, q="abc")
    assert exc_info.value.status_code == 404

    # 200
    res = await get_series_cloud_candidates(1, q="abc")
    assert "items" in res
    assert len(res["items"]) == 1
    assert res["items"][0]["gid"] == 100


@pytest.mark.asyncio
async def test_series_cloud_items_flow_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import galleryvault.app.routers.series as series_mod

    s = Series(id=1, name="Test Series", match_key=None, name_manual=True, created_at=None)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get(self, sid):
            return s if sid == 1 else None

        async def add_cloud_items_flow(self, sid, gids):
            return {"added_local": 1, "added_cloud": 1, "skipped": 1}

    class FakeSession:
        def begin(self):
            class Ctx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

            return Ctx()

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)

    # 404
    with pytest.raises(HTTPException) as exc_info:
        await add_series_cloud_items(999, SeriesCloudItemsRequest(gids=[100, 200]))
    assert exc_info.value.status_code == 404

    # Success
    res = await add_series_cloud_items(1, SeriesCloudItemsRequest(gids=[100, 200, 300]))
    assert res["id"] == 1
    assert res["added_local"] == 1
    assert res["added_cloud"] == 1
    assert res["skipped"] == 1


@pytest.mark.asyncio
async def test_series_cloud_items_remove_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import galleryvault.app.routers.series as series_mod

    s = Series(id=1, name="Test Series", match_key=None, name_manual=True, created_at=None)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get(self, sid):
            return s if sid == 1 else None

        async def remove_cloud_items(self, sid, gids):
            return len(gids)

    class FakeSession:
        def begin(self):
            class Ctx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

            return Ctx()

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)

    # 404
    with pytest.raises(HTTPException) as exc_info:
        await remove_series_cloud_items(999, SeriesCloudItemsRequest(gids=[100, 200]))
    assert exc_info.value.status_code == 404

    # Success
    res = await remove_series_cloud_items(1, SeriesCloudItemsRequest(gids=[100, 200]))
    assert res["id"] == 1
    assert res["removed"] == 2


@pytest.mark.asyncio
async def test_series_items_remove_with_gids(monkeypatch: pytest.MonkeyPatch) -> None:
    import galleryvault.app.routers.series as series_mod

    s = Series(id=1, name="Test Series", match_key=None, name_manual=True, created_at=None)
    removed_ids: list[int] = []

    class FakeRepo:
        def __init__(self, session):
            pass

        async def get(self, sid):
            return s if sid == 1 else None

        async def remove_items(self, sid, gallery_ids):
            removed_ids.extend(gallery_ids)
            return len(gallery_ids)

    class FakeScalars:
        def all(self):
            return [555]

    class FakeSession:
        def begin(self):
            class Ctx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

            return Ctx()

        async def scalars(self, stmt):
            return FakeScalars()

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(series_mod, "get_session", fake_get_session)
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)

    res = await remove_series_items(1, SeriesItemsRequest(gallery_ids=[10], gids=[999]))
    assert res["id"] == 1
    assert res["removed"] == 2
    assert 10 in removed_ids
    assert 555 in removed_ids


@pytest.mark.asyncio
async def test_series_repository_cloud_flow() -> None:
    session = AsyncMock()
    repo = SeriesRepository(session)

    # 1. clean_gids is empty
    r0 = await repo.add_cloud_items_flow(1, [])
    assert r0 == {"added_local": 0, "added_cloud": 0, "skipped": 0}

    # 2. Local has gid=100 (gallery.id=10), favorites has gid=200, neither has gid=300
    class LocalRow:
        id = 10
        gid = 100

    local_exec_result = MagicMock()
    local_exec_result.all.return_value = [LocalRow()]

    fav_scalars_result = MagicMock()
    fav_scalars_result.all.return_value = [200]

    async def fake_execute(stmt):
        return local_exec_result

    async def fake_scalars(stmt):
        return fav_scalars_result

    session.execute = AsyncMock(side_effect=fake_execute)
    session.scalars = AsyncMock(side_effect=fake_scalars)

    r = await repo.add_cloud_items_flow(1, [100, 200, 300])
    assert r["added_local"] == 1
    assert r["added_cloud"] == 1
    assert r["skipped"] == 1

    # 3. remove_cloud_items
    del_result = MagicMock(rowcount=1)
    session.execute = AsyncMock(return_value=del_result)
    rem_cnt = await repo.remove_cloud_items(1, [200])
    assert rem_cnt == 1
