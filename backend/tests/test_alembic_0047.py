import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from galleryvault.config import get_settings


def _load_migration():
    path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "0047_gallery_update_confirmed_at.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0047", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_chain_is_fixed() -> None:
    migration = _load_migration()
    assert migration.revision == "0047_update_confirmed_at"
    assert migration.down_revision == "0046_task_runs"
    assert len(migration.revision) <= 32


@pytest.mark.asyncio
async def test_alembic_0047_adds_and_drops_the_nullable_column():
    migration = _load_migration()
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        await engine.dispose()
        pytest.skip(f"Database connection unavailable: {exc}")

    schema = f"t0047_{uuid.uuid4().hex[:10]}"
    columns = text(
        "SELECT is_nullable, data_type FROM information_schema.columns "
        "WHERE table_schema = :schema AND column_name = 'confirmed_at'"
    )

    def _run(sync_conn, direction: str) -> None:
        sync_conn.execute(text(f"SET search_path TO {schema}"))
        with Operations.context(MigrationContext.configure(sync_conn)):
            getattr(migration, direction)()

    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"CREATE TABLE {schema}.gallery_updates (id BIGINT)"))
            await conn.execute(text(f"INSERT INTO {schema}.gallery_updates VALUES (1)"))
            await conn.run_sync(_run, "upgrade")
            added = (await conn.execute(columns, {"schema": schema})).all()
            kept = await conn.scalar(text(f"SELECT count(*) FROM {schema}.gallery_updates"))
            await conn.run_sync(_run, "downgrade")
            dropped = (await conn.execute(columns, {"schema": schema})).all()
        assert added == [("YES", "timestamp with time zone")]
        assert kept == 1
        assert dropped == []
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await engine.dispose()
