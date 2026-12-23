"""Real-PostgreSQL regression tests for DownloadRepository.retry_all(statuses=...).

Verifies that scoped retry-all (`statuses=["failed"]`) skips any gid that
already has an active (`pending` or `downloading`) row, avoiding collisions
with the partial unique index ``idx_download_tasks_active_gid`` that would
otherwise roll back the entire batch with IntegrityError / HTTP 409.
Runs inside an outer rolled-back transaction so real Postgres constraints are
enforced without mutating existing test database rows.
"""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from galleryvault.config import get_settings
from galleryvault.db.models import DownloadTask
from galleryvault.db.repositories.downloads import DownloadRepository


@pytest.mark.asyncio
async def test_retry_all_scoped_failed_skips_gid_with_existing_pending_pg():
    db_url = get_settings().database_url
    try:
        engine = create_async_engine(db_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")

    base_gid = 8_900_000 + (uuid.uuid4().int % 50_000)
    gid_conflict = base_gid
    gid_downloading = base_gid + 1
    gid_independent = base_gid + 2
    gid_cancelled = base_gid + 3

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            try:
                session = AsyncSession(bind=conn, expire_on_commit=False)
                existing_pending = DownloadTask(
                    gid=gid_conflict,
                    token="tok1",
                    title="Conflict Pending",
                    status="pending",
                    quality="resample",
                )
                old_failed = DownloadTask(
                    gid=gid_conflict,
                    token="tok1",
                    title="Conflict Old Failed",
                    status="failed",
                    quality="resample",
                    error_message="network timeout",
                )
                existing_downloading = DownloadTask(
                    gid=gid_downloading,
                    token="tok2",
                    title="Active Downloading",
                    status="downloading",
                    quality="resample",
                )
                dl_old_failed = DownloadTask(
                    gid=gid_downloading,
                    token="tok2",
                    title="Downloading Old Failed",
                    status="failed",
                    quality="resample",
                    error_message="network timeout",
                )
                independent_failed = DownloadTask(
                    gid=gid_independent,
                    token="tok3",
                    title="Independent Failed",
                    status="failed",
                    quality="resample",
                    error_message="network timeout",
                )
                cancelled_row = DownloadTask(
                    gid=gid_cancelled,
                    token="tok4",
                    title="User Cancelled",
                    status="cancelled",
                    quality="resample",
                )
                session.add_all(
                    [
                        existing_pending,
                        old_failed,
                        existing_downloading,
                        dl_old_failed,
                        independent_failed,
                        cancelled_row,
                    ]
                )
                await session.flush()

                repo = DownloadRepository(session)
                retried_ids = await repo.retry_all(statuses=["failed"])
                await session.flush()

                assert independent_failed.id in retried_ids
                assert old_failed.id not in retried_ids
                assert existing_pending.id not in retried_ids
                assert dl_old_failed.id not in retried_ids
                assert existing_downloading.id not in retried_ids
                assert cancelled_row.id not in retried_ids

                rows = (
                    await session.execute(
                        select(DownloadTask).where(
                            DownloadTask.id.in_(
                                [
                                    existing_pending.id,
                                    old_failed.id,
                                    existing_downloading.id,
                                    dl_old_failed.id,
                                    independent_failed.id,
                                    cancelled_row.id,
                                ]
                            )
                        )
                    )
                ).scalars().all()
                by_id = {row.id: row for row in rows}
                assert by_id[existing_pending.id].status == "pending"
                assert by_id[old_failed.id].status == "failed"
                assert by_id[existing_downloading.id].status == "downloading"
                assert by_id[dl_old_failed.id].status == "failed"
                assert by_id[independent_failed.id].status == "pending"
                assert by_id[independent_failed.id].error_message is None
                assert by_id[cancelled_row.id].status == "cancelled"

                # Legacy retry_all(statuses=None) path also respects active gid uniqueness.
                all_retried = await repo.retry_all(statuses=None)
                await session.flush()
                assert existing_pending.id in all_retried
                assert cancelled_row.id in all_retried
                assert old_failed.id not in all_retried
                assert dl_old_failed.id not in all_retried
                await session.close()
            finally:
                await trans.rollback()
    finally:
        await engine.dispose()
