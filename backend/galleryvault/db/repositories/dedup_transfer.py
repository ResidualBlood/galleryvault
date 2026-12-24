"""Hand a gallery's user data to the copy that is kept (docs/specs/dedup-series.md §13.5).

The caller owns the transaction and deletes nothing until it has committed.  Running
it again changes nothing, so a failed deletion can simply be retried.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Gallery, GalleryTag, ReadingProgress, SeriesItem, Tag
from .galleries_common import _dialect_insert
from .galleries_transfer import (
    _series_removals_query,
    local_list_items_transfer_stmt,
    reading_progress_transfer_stmt,
    series_items_transfer_stmt,
)


def merged_note(kept: str | None, gone: str | None) -> str | None:
    if not gone:
        return kept
    if not kept:
        return gone
    # Whole lines only: "好看" is not already said by "不好看，删".
    held, new = ("\n".join(["", *note.splitlines(), ""]) for note in (kept, gone))
    return kept if new in held else f"{kept}\n{gone}"


def local_tags_transfer_stmt(
    session: AsyncSession, *, old_gallery_id: int, new_gallery_id: int
) -> Any:
    insert_stmt, _greatest = _dialect_insert(session, GalleryTag)
    ins = insert_stmt.from_select(
        ["gallery_id", "tag_id"],
        select(literal(new_gallery_id, type_=GalleryTag.gallery_id.type), GalleryTag.tag_id)
        .join(Tag, Tag.id == GalleryTag.tag_id)
        .where(GalleryTag.gallery_id == old_gallery_id, Tag.namespace == "local"),
    )
    return ins.on_conflict_do_nothing(index_elements=["gallery_id", "tag_id"])


async def transfer_to_keeper(
    session: AsyncSession,
    *,
    redundant_id: int,
    keeper_id: int,
    same_bytes: bool,
    page_count: int,
) -> None:
    """``same_bytes``: both hold exactly the same pages, so page numbers still line up."""
    redundant = await session.get(Gallery, redundant_id, with_for_update=True)
    keeper = await session.get(Gallery, keeper_id, with_for_update=True)
    if redundant is None or keeper is None:
        raise LookupError("a gallery of the pair is gone")

    await session.execute(
        local_list_items_transfer_stmt(
            session, old_gallery_id=redundant_id, new_gallery_id=keeper_id
        )
    )
    membership = await session.get(SeriesItem, redundant_id)
    if (
        membership is not None
        and membership.source == "manual"
        and membership.series_id
        not in (await session.scalars(_series_removals_query(keeper.gid))).all()
    ):
        await session.execute(
            series_items_transfer_stmt(
                session, old_gallery_id=redundant_id, new_gallery_id=keeper_id
            )
        )
    if keeper.local_rating is None:
        keeper.local_rating = redundant.local_rating
    keeper.local_note = merged_note(keeper.local_note, redundant.local_note)
    await session.execute(
        local_tags_transfer_stmt(session, old_gallery_id=redundant_id, new_gallery_id=keeper_id)
    )
    if same_bytes and await session.get(ReadingProgress, keeper_id) is None:
        await session.execute(
            reading_progress_transfer_stmt(
                session,
                old_gallery_id=redundant_id,
                new_gallery_id=keeper_id,
                new_page_count=page_count,
            )
        )
