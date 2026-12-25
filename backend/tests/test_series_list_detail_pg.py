from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app.routers.galleries.detail import get_gallery
from galleryvault.app.routers.series import get_series, list_series
from galleryvault.config import get_settings
from galleryvault.db.models import (
    Base,
    FavoriteItem,
    Gallery,
    GalleryMetadata,
    Series,
    SeriesCloudItem,
    SeriesItem,
)


@asynccontextmanager
async def _throwaway_db():
    url = make_url(get_settings().database_url)
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        await admin.dispose()
        pytest.skip(f"Database connection unavailable: {exc}")
    name = f"gv_series_ui_{uuid.uuid4().hex[:10]}"
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(url.set(database=name))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await conn.run_sync(Base.metadata.create_all)
        yield engine, async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        await admin.dispose()


def _make_gallery(
    index: int,
    *,
    title: str,
    category: str = "doujinshi",
    posted_at: datetime | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    page_count: int = 20,
) -> Gallery:
    created = created_at or updated_at or (datetime(2025, 1, 1, tzinfo=UTC) + timedelta(minutes=index))
    updated = updated_at or created
    return Gallery(
        gid=500000 + index,
        token=f"tok{index:06d}",
        title=title,
        category=category,
        storage_type="folder",
        storage_path=f"/synthetic/g-{index}",
        path_hash=f"synth-hash-{index}",
        storage_signature=f"sig-{index}",
        page_count=page_count,
        posted_at=posted_at,
        created_at=created,
        updated_at=updated,
        trashed=False,
    )


@pytest.mark.asyncio
async def test_series_list_search_sort_category_and_detail_pg() -> None:
    async with _throwaway_db() as (_, factory):
        base = datetime(2025, 1, 1, tzinfo=UTC)
        async with factory() as session, session.begin():
            s_alpha = Series(
                name="Alpha Harbor",
                match_key="s::a::alpha",
                name_manual=False,
                created_at=base + timedelta(days=1),
            )
            s_beta = Series(
                name="Beta Garden",
                match_key="s::b::beta",
                name_manual=False,
                created_at=base + timedelta(days=2),
            )
            s_cg = Series(
                name="Gamma Artbook",
                match_key=None,
                name_manual=True,
                created_at=base + timedelta(days=5),
            )
            s_empty = Series(
                name="Delta Empty",
                match_key=None,
                name_manual=True,
                created_at=base + timedelta(days=6),
            )
            session.add_all([s_alpha, s_beta, s_cg, s_empty])
            await session.flush()

            g1 = _make_gallery(
                1,
                title="[A] Alpha Harbor 10",
                category="doujinshi",
                posted_at=base + timedelta(days=1),
                updated_at=base + timedelta(days=10),
            )
            g2 = _make_gallery(
                2,
                title="[A] Alpha Harbor 2",
                category="doujinshi",
                posted_at=base + timedelta(days=3),
                updated_at=base + timedelta(days=10),
            )
            g3 = _make_gallery(
                3,
                title="[A] Alpha Harbor 1",
                category="manga",
                posted_at=base + timedelta(days=2),
                updated_at=base + timedelta(days=10),
            )
            g4 = _make_gallery(
                4,
                title="[A] Alpha Harbor Extra",
                category="doujinshi",
                posted_at=base + timedelta(days=20),
                updated_at=base + timedelta(days=10),
            )
            g5 = _make_gallery(
                5,
                title="[B] Beta Garden 1",
                category="manga",
                posted_at=base + timedelta(days=1),
                updated_at=base + timedelta(days=30),
            )
            g6 = _make_gallery(
                6,
                title="[C] Gamma Artbook 1",
                category="artistcg",
                posted_at=base + timedelta(days=1),
                updated_at=base + timedelta(days=15),
            )
            session.add_all([g1, g2, g3, g4, g5, g6])
            await session.flush()

            session.add_all(
                [
                    SeriesItem(series_id=s_alpha.id, gallery_id=g1.id, source="auto"),
                    SeriesItem(series_id=s_alpha.id, gallery_id=g2.id, source="auto"),
                    SeriesItem(series_id=s_alpha.id, gallery_id=g3.id, source="auto"),
                    SeriesItem(series_id=s_alpha.id, gallery_id=g4.id, source="manual"),
                    SeriesItem(series_id=s_beta.id, gallery_id=g5.id, source="auto"),
                    SeriesItem(series_id=s_cg.id, gallery_id=g6.id, source="manual"),
                ]
            )

            session.add_all(
                [
                    FavoriteItem(
                        favcat=1,
                        gid=777001,
                        token="ctok1",
                        title="[A] Alpha Harbor Side Early",
                        url="https://e-hentai.org/g/777001/ctok1/",
                    ),
                    FavoriteItem(
                        favcat=2,
                        gid=777001,
                        token="ctok1",
                        title="[A] Alpha Harbor Side Early",
                        url="https://e-hentai.org/g/777001/ctok1/",
                    ),
                    GalleryMetadata(
                        gid=777001,
                        token="ctok1",
                        title="[A] Alpha Harbor Side Early",
                        category="doujinshi",
                        file_count=18,
                        posted_at=base + timedelta(days=12),
                    ),
                    SeriesCloudItem(series_id=s_alpha.id, gid=777001, source="auto"),
                ]
            )
            alpha_id = s_alpha.id
            beta_id = s_beta.id
            cg_id = s_cg.id
            empty_id = s_empty.id
            g1_id = g1.id
            g3_id = g3.id

        async with factory() as session:
            comics = await list_series(category="comics", sort="updated", session=session)
            assert comics["total"] == 2
            assert [item["id"] for item in comics["items"]] == [beta_id, alpha_id]
            assert all("galleries" not in item for item in comics["items"])

            by_count = await list_series(category="comics", sort="count", session=session)
            assert [item["id"] for item in by_count["items"]] == [alpha_id, beta_id]
            assert by_count["items"][0]["count"] == 5
            assert by_count["items"][0]["local_count"] == 4
            assert by_count["items"][0]["cloud_count"] == 1
            assert by_count["items"][0]["cover_url"] == f"/api/galleries/{g3_id}/thumb/0"

            by_name = await list_series(category="all", sort="name", session=session)
            assert [item["name"] for item in by_name["items"]] == [
                "Alpha Harbor",
                "Beta Garden",
                "Delta Empty",
                "Gamma Artbook",
            ]

            other = await list_series(category="other", sort="name", session=session)
            assert [item["id"] for item in other["items"]] == [empty_id, cg_id]

            searched = await list_series(category="all", q="harbor", session=session)
            assert [item["id"] for item in searched["items"]] == [alpha_id]

            paged = await list_series(category="all", sort="name", page=2, page_size=2, session=session)
            assert paged["total"] == 4
            assert [item["name"] for item in paged["items"]] == ["Delta Empty", "Gamma Artbook"]

            detail_p1 = await get_series(alpha_id, page=1, page_size=3, session=session)
            assert detail_p1["total"] == 5
            assert detail_p1["count"] == 5
            assert [m["title"] for m in detail_p1["galleries"]] == [
                "[A] Alpha Harbor 1",
                "[A] Alpha Harbor 2",
                "[A] Alpha Harbor 10",
            ]

            detail_p2 = await get_series(alpha_id, page=2, page_size=3, session=session)
            assert [m["title"] for m in detail_p2["galleries"]] == [
                "[A] Alpha Harbor Side Early",
                "[A] Alpha Harbor Extra",
            ]

            with pytest.raises(HTTPException) as exc:
                await get_series(999999, session=session)
            assert exc.value.status_code == 404

            gallery_res = await get_gallery(g1_id, session=session)
            assert gallery_res["series"] == {"id": alpha_id, "name": "Alpha Harbor", "author": None}


@pytest.mark.asyncio
async def test_series_updated_sort_uses_ingest_time_and_cover_matches_first_volume_pg() -> None:
    async with _throwaway_db() as (_, factory):
        base = datetime(2025, 1, 1, tzinfo=UTC)
        async with factory() as session, session.begin():
            s_old_ingest_touched = Series(
                name="Old Ingest Synced",
                match_key="s::u::old",
                name_manual=False,
                created_at=base + timedelta(days=1),
            )
            s_new_ingest = Series(
                name="New Ingest Untouched",
                match_key="s::u::new",
                name_manual=False,
                created_at=base + timedelta(days=1),
            )
            s_cloud_only = Series(
                name="Cloud Only Series",
                match_key="s::u::cloud",
                name_manual=False,
                created_at=base + timedelta(days=1),
            )
            session.add_all([s_old_ingest_touched, s_new_ingest, s_cloud_only])
            await session.flush()

            g_vol2 = _make_gallery(
                10,
                title="[A] Old Ingest 2",
                category="doujinshi",
                posted_at=base + timedelta(days=1),
                created_at=base + timedelta(days=5),
                updated_at=base + timedelta(days=90),
            )
            g_vol1 = _make_gallery(
                11,
                title="[A] Old Ingest 1",
                category="doujinshi",
                posted_at=base + timedelta(days=10),
                created_at=base + timedelta(days=5),
                updated_at=base + timedelta(days=90),
            )
            g_new = _make_gallery(
                12,
                title="[B] New Ingest 1",
                category="manga",
                posted_at=base + timedelta(days=2),
                created_at=base + timedelta(days=20),
                updated_at=base + timedelta(days=20),
            )
            session.add_all([g_vol2, g_vol1, g_new])
            await session.flush()

            session.add_all(
                [
                    SeriesItem(series_id=s_old_ingest_touched.id, gallery_id=g_vol2.id, source="auto"),
                    SeriesItem(series_id=s_old_ingest_touched.id, gallery_id=g_vol1.id, source="auto"),
                    SeriesItem(series_id=s_new_ingest.id, gallery_id=g_new.id, source="auto"),
                    FavoriteItem(
                        favcat=1,
                        gid=888001,
                        token="ctok888",
                        title="[C] Cloud Only 1",
                        url="https://e-hentai.org/g/888001/ctok888/",
                    ),
                    GalleryMetadata(
                        gid=888001,
                        token="ctok888",
                        title="[C] Cloud Only 1",
                        category="doujinshi",
                        file_count=12,
                        posted_at=base + timedelta(days=15),
                        updated_at=base + timedelta(days=100),
                    ),
                    SeriesCloudItem(series_id=s_cloud_only.id, gid=888001, source="auto"),
                ]
            )
            old_id = s_old_ingest_touched.id
            new_id = s_new_ingest.id
            cloud_id = s_cloud_only.id
            vol1_id = g_vol1.id

        async with factory() as session:
            listed = await list_series(category="comics", sort="updated", session=session)
            assert [item["id"] for item in listed["items"]] == [new_id, cloud_id, old_id]

            old_card = next(item for item in listed["items"] if item["id"] == old_id)
            old_detail = await get_series(old_id, session=session)
            assert old_card["cover_url"] == f"/api/galleries/{vol1_id}/thumb/0"
            assert old_card["cover_url"] == old_detail["cover_url"]
            assert old_card["cover_url"] == old_detail["galleries"][0]["cover_url"]


def test_series_page_size_500_is_clamped_not_422(monkeypatch: pytest.MonkeyPatch) -> None:
    from galleryvault.app.main import app
    from galleryvault.app.routers import series as series_mod
    from galleryvault.app.state import app_state
    from galleryvault.auth import create_session, hash_password

    class FakeRepo:
        def __init__(self, session) -> None:
            self.session = session

        async def list_paged(self, page=1, page_size=25, show_all=False, *, q=None, category=None, sort="updated"):
            return [], 0

        async def get_with_galleries(self, series_id: int):
            return Series(id=series_id, name="Clamp Check", match_key=None, name_manual=True, created_at=None), []

    async def fake_resolve(session, fallback_dep=None):
        return session

    original = app_state.settings or app.state.settings
    updated = original.model_copy(
        update={
            "auth_secret": "unit-test-secret",
            "auth_password_hash": hash_password("correct horse"),
            "auth_password": None,
        }
    )
    app_state.settings = updated
    app.state.settings = updated
    monkeypatch.setattr(series_mod, "SeriesRepository", FakeRepo)
    monkeypatch.setattr(series_mod, "resolve_session", fake_resolve)
    try:
        with TestClient(app) as client:
            client.cookies.set(
                "galleryvault_session", create_session("unit-test-secret", 60)
            )
            list_res = client.get("/api/series?page=1&page_size=500")
            assert list_res.status_code == 200, list_res.text
            assert list_res.json()["page_size"] == 200

            detail_res = client.get("/api/series/1?page=1&page_size=500")
            assert detail_res.status_code == 200, detail_res.text
            assert detail_res.json()["page_size"] == 200
    finally:
        app_state.settings = original
        app.state.settings = original


@pytest.mark.asyncio
async def test_series_list_sql_count_constant_and_700_series_latency_pg() -> None:
    async with _throwaway_db() as (engine, factory):
        base = datetime(2025, 1, 1, tzinfo=UTC)

        async def seed_batch(start_idx: int, count: int, max_members: int) -> None:
            async with factory() as session, session.begin():
                series_rows = [
                    Series(
                        name=f"Synthetic Series {i % 350:04d}",
                        match_key=f"s::synth::{i:04d}",
                        name_manual=False,
                        created_at=base + timedelta(minutes=i),
                    )
                    for i in range(start_idx, start_idx + count)
                ]
                session.add_all(series_rows)
                await session.flush()

                galleries: list[Gallery] = []
                series_map: list[int] = []
                seq = start_idx * 100
                for offset, s_row in enumerate(series_rows):
                    idx = start_idx + offset
                    members_n = max_members if idx % 10 == 0 else (2 + (idx % 6))
                    cat = "artistcg" if idx % 15 == 0 else "doujinshi"
                    for m in range(members_n):
                        seq += 1
                        galleries.append(
                            _make_gallery(
                                seq,
                                title=f"[Synth] Work {idx:04d} Vol.{m + 1}",
                                category=cat,
                                posted_at=base + timedelta(minutes=seq),
                                updated_at=base + timedelta(minutes=idx * 10 + m),
                            )
                        )
                        series_map.append(s_row.id)
                session.add_all(galleries)
                await session.flush()

                session.add_all(
                    [
                        SeriesItem(series_id=sid, gallery_id=g.id, source="auto")
                        for sid, g in zip(series_map, galleries, strict=True)
                    ]
                )

        await seed_batch(0, 20, max_members=40)

        queries: list[str] = []

        def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
        try:
            async with factory() as session:
                queries.clear()
                res_small = await list_series(page=1, page_size=24, category="comics", sort="updated", session=session)
                sql_count_small = len(queries)
                assert res_small["total"] > 0

            await seed_batch(20, 680, max_members=40)

            async with factory() as session:
                await list_series(page=1, page_size=24, category="comics", sort="updated", session=session)

                queries.clear()
                started = time.perf_counter()
                res_large = await list_series(page=1, page_size=24, category="comics", sort="updated", session=session)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                sql_count_large = len(queries)

                assert res_large["total"] >= 600
                assert len(res_large["items"]) == 24
                assert sql_count_large == sql_count_small
                assert sql_count_large <= 4
                assert [item["author"] for item in res_large["items"]] == ["Synth"] * 24
                assert elapsed_ms < 300.0, f"list_series took {elapsed_ms:.1f}ms (budget 300ms)"
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)


@pytest.mark.asyncio
async def test_series_list_names_the_author_only_for_shared_names_pg() -> None:
    async with _throwaway_db() as (_, factory):
        shelves = {
            "Tide": ("[Maker North] Tide 1", "[Maker North] Tide 2"),
            "Tide ": ("[Maker South] Tide 1",),
            "Reef": ("[Maker East] Reef 1",),
        }
        async with factory() as session, session.begin():
            index = 0
            for key, titles in shelves.items():
                row = Series(name=key.strip(), match_key=f"s::{index}", name_manual=False)
                session.add(row)
                await session.flush()
                for title in titles:
                    index += 1
                    gallery = _make_gallery(index, title=title)
                    session.add(gallery)
                    await session.flush()
                    session.add(SeriesItem(series_id=row.id, gallery_id=gallery.id, source="auto"))
            session.add(Series(name="Reef Notes", match_key=None, name_manual=True))

        async with factory() as session:
            listed = await list_series(category="all", sort="name", session=session)
            searched = await list_series(category="all", q="Tide", page_size=1, session=session)
            details = [await get_gallery(gallery_id, session=session) for gallery_id in (1, 3, 4)]

        assert [(d["series"]["name"], d["series"]["author"]) for d in details] == [
            ("Tide", "Maker North"),
            ("Tide", "Maker South"),
            ("Reef", None),
        ]

        assert sorted((item["name"], item["author"] or "") for item in listed["items"]) == [
            ("Reef", ""),
            ("Reef Notes", ""),
            ("Tide", "Maker North"),
            ("Tide", "Maker South"),
        ]
        assert all("name_shared" not in item for item in listed["items"])
        assert searched["items"][0]["author"] in {"Maker North", "Maker South"}
