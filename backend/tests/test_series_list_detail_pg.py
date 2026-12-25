from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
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
    updated_at: datetime | None = None,
    page_count: int = 20,
) -> Gallery:
    now = updated_at or datetime(2025, 1, 1, tzinfo=UTC) + timedelta(minutes=index)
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
        created_at=now,
        updated_at=now,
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
            assert by_count["items"][0]["cover_url"] == f"/api/galleries/{g1_id}/thumb/0"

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
            assert gallery_res["series"] == {"id": alpha_id, "name": "Alpha Harbor"}


@pytest.mark.asyncio
async def test_series_list_sql_count_constant_and_700_series_latency_pg() -> None:
    async with _throwaway_db() as (engine, factory):
        base = datetime(2025, 1, 1, tzinfo=UTC)

        async def seed_batch(start_idx: int, count: int, max_members: int) -> None:
            async with factory() as session, session.begin():
                series_rows = [
                    Series(
                        name=f"Synthetic Series {i:04d}",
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
                assert elapsed_ms < 300.0, f"list_series took {elapsed_ms:.1f}ms (budget 300ms)"
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
