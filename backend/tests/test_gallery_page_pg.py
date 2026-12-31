from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from galleryvault.app.dependencies import get_session
from galleryvault.app.routers.galleries_media import router
from galleryvault.config import get_settings
from galleryvault.db.models import Gallery, GalleryPage


@pytest.mark.parametrize("kind", ["folder", "cbz"])
async def test_page_response_and_point_query_pg(tmp_path: Path, kind: str) -> None:
    sources = []
    for book in range(2):
        path = tmp_path / f"{book}-book"
        files = {"first.jpg": bytes([book, 1]), "last.png": bytes([book, 2])}
        if kind == "cbz":
            path = path.with_suffix(".cbz")
            with ZipFile(path, "w") as archive:
                for name, body in files.items():
                    archive.writestr(name, body)
        else:
            path.mkdir()
            for name, body in files.items():
                (path / name).write_bytes(body)
        sources.append(path)

    engine = create_async_engine(get_settings().database_url)
    page_queries = []
    expected_points = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def capture_page_queries(_conn, _cursor, stmt, params, _context, _many):
        if stmt.startswith("SELECT") and "FROM gallery_pages" in stmt:
            page_queries.append((stmt, params))

    try:
        try:
            connection = await engine.connect()
        except (OSError, OperationalError) as exc:
            pytest.skip(f"Database connection unavailable: {exc}")
        try:
            await connection.execute(text("CREATE TEMP TABLE galleries (LIKE galleries INCLUDING ALL)"))
            await connection.execute(
                text("CREATE TEMP TABLE gallery_pages (LIKE gallery_pages INCLUDING ALL)")
            )
            async with AsyncSession(bind=connection) as session:
                session.add_all([
                    Gallery(
                        id=number,
                        gid=number + 1,
                        title=f"Book {number}",
                        storage_type=kind,
                        storage_path=str(path),
                        path_hash=str(number),
                        storage_signature=str(number),
                    )
                    for number, path in enumerate(sources, 1)
                ])
                session.add_all([
                    GalleryPage(gallery_id=number, page_index=index, member_name=name, media_type=ext)
                    for number in (1, 2)
                    for index, name, ext in ((0, "first.jpg", "jpg"), (2, "last.png", "png"))
                ])
                await session.commit()
            await connection.commit()

            async def test_session():
                async with AsyncSession(bind=connection) as session:
                    yield session

            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[get_session] = test_session
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                for identifier, gallery_id in ((1, 1), (2, 2), (3, 2)):
                    for index, media_type, suffix in ((0, "image/jpeg", 1), (2, "image/png", 2)):
                        response = await client.get(f"/api/galleries/{identifier}/pages/{index}")
                        assert (response.status_code, response.headers["content-type"], response.content) == (
                            200, media_type, bytes([gallery_id - 1, suffix])
                        )
                        expected_points.append((gallery_id, index))

                successful_queries = page_queries.copy()
                for index in (1, 3, 2**31):
                    response = await client.get(f"/api/galleries/1/pages/{index}")
                    assert (response.status_code, response.json()) == (404, {"detail": "Page not found"})
                response = await client.get("/api/galleries/99/pages/0")
                assert (response.status_code, response.json()) == (404, {"detail": "Gallery not found"})
                await connection.execute(text("UPDATE galleries SET trashed = true WHERE id = 2"))
                await connection.commit()
                assert (await client.get("/api/galleries/2/pages/0")).content == b"\x01\x01"
                response = await client.get("/api/galleries/3/pages/0")
                assert (response.status_code, response.json()) == (404, {"detail": "Gallery not found"})
            assert len(successful_queries) == len(expected_points)
            for (query, params), expected in zip(successful_queries, expected_points, strict=True):
                assert "gallery_pages.page_index =" in query
                assert params == expected
        finally:
            await connection.close()
    finally:
        await engine.dispose()
