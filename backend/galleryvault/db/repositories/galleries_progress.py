from datetime import UTC, datetime

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import GalleryPage, ReadingHistory, ReadingProgress
from .galleries_common import _dialect_insert
from .galleries_transfer import transfer_user_data as _transfer_user_data


class GalleryProgressMixin:
    session: AsyncSession

    async def upsert_progress(
        self, gallery_id: int, current_page: int, total_pages: int | None
    ) -> ReadingProgress:
        row = await self.session.get(ReadingProgress, gallery_id)
        if row is None:
            row = ReadingProgress(
                gallery_id=gallery_id, current_page=current_page, total_pages=total_pages
            )
            self.session.add(row)
        else:
            row.current_page, row.total_pages, row.updated_at = (
                current_page,
                total_pages,
                datetime.now(UTC),
            )
        await self.session.flush()
        return row

    async def advance_progress(
        self, gallery_id: int, current_page: int, total_pages: int | None
    ) -> tuple[ReadingProgress, bool]:
        if not callable(getattr(self.session, "execute", None)):
            return await self._advance_progress_read_modify_write(
                gallery_id, current_page, total_pages
            )
        insert_stmt, greatest = _dialect_insert(self.session, ReadingProgress)
        insert_stmt = insert_stmt.values(
            gallery_id=gallery_id,
            current_page=current_page,
            total_pages=total_pages,
            updated_at=datetime.now(UTC),
        )
        advancing = insert_stmt.excluded.current_page > ReadingProgress.current_page
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=[ReadingProgress.gallery_id],
            set_={
                "current_page": greatest(
                    ReadingProgress.current_page, insert_stmt.excluded.current_page
                ),
                "total_pages": case(
                    (advancing, insert_stmt.excluded.total_pages),
                    else_=ReadingProgress.total_pages,
                ),
                "updated_at": case(
                    (advancing, insert_stmt.excluded.updated_at),
                    else_=ReadingProgress.updated_at,
                ),
            },
        ).returning(
            ReadingProgress.gallery_id,
            ReadingProgress.current_page,
            ReadingProgress.total_pages,
            ReadingProgress.updated_at,
        )
        stored_gid, stored_page, stored_total, stored_updated = (
            await self.session.execute(stmt)
        ).one()
        row = ReadingProgress(
            gallery_id=stored_gid,
            current_page=stored_page,
            total_pages=stored_total,
            updated_at=stored_updated,
        )
        return row, int(stored_page or 0) <= current_page

    async def _advance_progress_read_modify_write(
        self, gallery_id: int, current_page: int, total_pages: int | None
    ) -> tuple[ReadingProgress, bool]:
        row = await self.session.get(ReadingProgress, gallery_id)
        advanced = False
        if row is None:
            row = ReadingProgress(
                gallery_id=gallery_id, current_page=current_page, total_pages=total_pages
            )
            self.session.add(row)
            advanced = True
        elif current_page > int(row.current_page or 0):
            row.current_page, row.total_pages, row.updated_at = (
                current_page,
                total_pages,
                datetime.now(UTC),
            )
            advanced = True
        await self.session.flush()
        return row, advanced

    async def record_history(
        self, gallery_id: int, current_page: int, total_pages: int | None
    ) -> ReadingHistory:
        if not callable(getattr(self.session, "execute", None)):
            return await self._record_history_read_modify_write(
                gallery_id, current_page, total_pages
            )
        insert_stmt, greatest = _dialect_insert(self.session, ReadingHistory)
        insert_stmt = insert_stmt.values(
            gallery_id=gallery_id,
            current_page=current_page,
            total_pages=total_pages,
            last_read_at=datetime.now(UTC),
        )
        advancing = insert_stmt.excluded.current_page > ReadingHistory.current_page
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=[ReadingHistory.gallery_id],
            set_={
                "current_page": greatest(
                    ReadingHistory.current_page, insert_stmt.excluded.current_page
                ),
                "total_pages": case(
                    (advancing, insert_stmt.excluded.total_pages),
                    else_=ReadingHistory.total_pages,
                ),
                "last_read_at": insert_stmt.excluded.last_read_at,
            },
        ).returning(
            ReadingHistory.id,
            ReadingHistory.gallery_id,
            ReadingHistory.current_page,
            ReadingHistory.total_pages,
            ReadingHistory.last_read_at,
        )
        stored = (await self.session.execute(stmt)).one()
        return ReadingHistory(
            id=stored.id,
            gallery_id=stored.gallery_id,
            current_page=stored.current_page,
            total_pages=stored.total_pages,
            last_read_at=stored.last_read_at,
        )

    async def _record_history_read_modify_write(
        self, gallery_id: int, current_page: int, total_pages: int | None
    ) -> ReadingHistory:
        row = await self.session.scalar(
            select(ReadingHistory).where(ReadingHistory.gallery_id == gallery_id)
        )
        if row is None:
            row = ReadingHistory(
                gallery_id=gallery_id, current_page=current_page, total_pages=total_pages
            )
            self.session.add(row)
        else:
            row.current_page, row.total_pages, row.last_read_at = (
                current_page,
                total_pages,
                datetime.now(UTC),
            )
        await self.session.flush()
        return row

    async def page_count(self, gallery_id: int) -> int:
        counted = await self.session.scalar(
            select(func.count())
            .select_from(GalleryPage)
            .where(GalleryPage.gallery_id == gallery_id)
        )
        return int(counted or 0)

    async def clear_history(self) -> None:
        await self.session.execute(delete(ReadingHistory))

    async def clear_progress(self) -> None:
        await self.session.execute(delete(ReadingProgress))

    async def delete_progress(self, gallery_id: int) -> bool:
        deleted = False
        row = await self.session.get(ReadingProgress, gallery_id)
        if row is not None:
            await self.session.delete(row)
            deleted = True
        hist = await self.session.scalar(
            select(ReadingHistory).where(ReadingHistory.gallery_id == gallery_id)
        )
        if hist is not None:
            await self.session.delete(hist)
            deleted = True
        return deleted

    async def transfer_user_data(
        self,
        old_gallery_id: int,
        new_gallery_id: int,
        old_gid: int | None,
        new_gid: int | None,
    ) -> dict[str, int]:
        return await _transfer_user_data(
            self.session, old_gallery_id, new_gallery_id, old_gid, new_gid
        )
