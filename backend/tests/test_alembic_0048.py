"""Migration 0048 and the ORM models of the content-dedup tables.

Runs in a throwaway schema so the real test database is untouched.  Skipped
automatically when no database is reachable (host runs); the container
acceptance requires 0 skipped.
"""

import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from galleryvault.config import get_settings
from galleryvault.db.models import (
    DuplicateDecision,
    DuplicateLink,
    GalleryFingerprint,
    SeriesCloudItem,
    SeriesItemRemoval,
    SeriesTombstone,
)

TABLES = [
    "duplicate_decisions",
    "duplicate_links",
    "gallery_fingerprints",
    "series_item_removals",
    "series_tombstones",
]


def _load_migration_0048():
    for candidate in [
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "0048_dedup_content.py",
        Path("/app/alembic/versions/0048_dedup_content.py"),
    ]:
        if candidate.exists():
            spec = importlib.util.spec_from_file_location("migration_0048", candidate)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    msg = "0048_dedup_content.py not found"
    raise FileNotFoundError(msg)


migration_0048 = _load_migration_0048()


def test_revision_chain_is_fixed() -> None:
    assert migration_0048.revision == "0048_dedup_content"
    assert migration_0048.down_revision == "0047_update_confirmed_at"


def test_models_and_migration_name_the_same_tables() -> None:
    models = (
        DuplicateDecision,
        DuplicateLink,
        GalleryFingerprint,
        SeriesItemRemoval,
        SeriesTombstone,
    )
    assert sorted(model.__tablename__ for model in models) == TABLES


async def _run_migration(connection, schema_name, direction):
    def run(sync_conn):
        sync_conn.execute(text(f"SET search_path TO {schema_name}, public"))
        ctx = MigrationContext.configure(sync_conn)
        with Operations.context(ctx):
            getattr(migration_0048, direction)()

    await connection.run_sync(run)


async def _tables(conn, schema_name) -> list[str]:
    rows = await conn.execute(
        text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = :schema AND table_name = ANY(:names) ORDER BY 1"
        ),
        {"schema": schema_name, "names": TABLES},
    )
    return [row[0] for row in rows]


async def _create_referenced_tables(conn) -> None:
    """The existing tables the migration touches, reduced to their keys."""
    await conn.execute(
        text("CREATE TABLE galleries (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY)")
    )
    await conn.execute(
        text("CREATE TABLE series (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY)")
    )
    await conn.execute(
        text(
            "CREATE TABLE series_cloud_items ("
            "series_id BIGINT NOT NULL REFERENCES series(id) ON DELETE CASCADE, "
            "gid BIGINT NOT NULL, PRIMARY KEY (series_id, gid))"
        )
    )
    await conn.execute(text("CREATE TABLE app_config (key TEXT PRIMARY KEY, value JSONB)"))
    await conn.execute(text("CREATE TABLE task_runs (name TEXT)"))


async def _cloud_item_columns(conn, schema_name) -> list[str]:
    rows = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = :schema AND table_name = 'series_cloud_items' ORDER BY 1"
        ),
        {"schema": schema_name},
    )
    return [row[0] for row in rows]


async def _rejected(conn, statement: str) -> bool:
    """Whether the statement violates a constraint (rolled back either way)."""
    savepoint = await conn.begin_nested()
    try:
        await conn.execute(text(statement))
    except IntegrityError:
        await savepoint.rollback()
        return True
    await savepoint.rollback()
    return False


@pytest.mark.asyncio
async def test_alembic_0048_upgrade_downgrade_upgrade_and_constraints():
    db_url = get_settings().database_url
    try:
        engine = create_async_engine(db_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")

    schema_name = f"test_mig_0048_{uuid.uuid4().hex[:8]}"
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
            await conn.execute(text(f"SET search_path TO {schema_name}, public"))
            await _create_referenced_tables(conn)
            # A cloud member that exists before the migration keeps its row.
            series_id = await conn.scalar(text("INSERT INTO series DEFAULT VALUES RETURNING id"))
            await conn.execute(
                text("INSERT INTO series_cloud_items (series_id, gid) VALUES (:s, 900)"),
                {"s": series_id},
            )
            await conn.commit()

            await _run_migration(conn, schema_name, "upgrade")
            await conn.commit()
            assert await _tables(conn, schema_name) == TABLES
            assert await _cloud_item_columns(conn, schema_name) == ["gid", "series_id", "source"]

            await _run_migration(conn, schema_name, "downgrade")
            await conn.commit()
            assert await _tables(conn, schema_name) == []
            assert await _cloud_item_columns(conn, schema_name) == ["gid", "series_id"]

            await _run_migration(conn, schema_name, "upgrade")
            await conn.commit()
            await conn.execute(text(f"SET search_path TO {schema_name}, public"))
            assert await _tables(conn, schema_name) == TABLES
            # Nothing tells which existing cloud members were added by hand, so all
            # are kept as such; rows written afterwards are computed by default (§4.2).
            assert await conn.scalar(text("SELECT source FROM series_cloud_items")) == "manual"
            await conn.execute(
                text("INSERT INTO series_cloud_items (series_id, gid) VALUES (:s, 901)"),
                {"s": series_id},
            )
            later = text("SELECT source FROM series_cloud_items WHERE gid = 901")
            assert await conn.scalar(later) == "auto"

            indexes = {
                row[0]: row[1]
                for row in await conn.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE schemaname = :schema AND tablename = 'gallery_fingerprints'"
                    ),
                    {"schema": schema_name},
                )
            }
            for column in ("page_keys", "size_pairs", "band_keys", "title_keys", "author_keys"):
                assert "USING gin" in indexes[f"idx_gallery_fingerprints_{column}"]
            # The two counters change on every recompute.  An index naming them
            # would turn each of those updates into a rewrite of all five GIN
            # entries, so there is none and pages keep room for heap-only updates.
            assert not [name for name, definition in indexes.items() if "revision" in definition]
            options = await conn.scalar(
                text(
                    "SELECT reloptions FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = 'gallery_fingerprints'"
                ),
                {"schema": schema_name},
            )
            assert options == ["fillfactor=70"]

            gallery_id = await conn.scalar(
                text("INSERT INTO galleries DEFAULT VALUES RETURNING id")
            )
            await conn.execute(
                text(
                    "INSERT INTO gallery_fingerprints (gallery_id, algo, source_sig, meta_sig) "
                    "VALUES (:id, 1, 'sig', 'meta')"
                ),
                {"id": gallery_id},
            )
            defaults = (
                await conn.execute(
                    text(
                        "SELECT page_count, page_keys, keys_exact, size_pairs, looks, "
                        "looks_count, band_keys, title_keys, author_keys, author_skipped, "
                        "revision, links_revision, error, looks_checked_at "
                        "FROM gallery_fingerprints"
                    )
                )
            ).one()
            assert tuple(defaults) == (0, [], False, [], b"", 0, [], [], [], [], 1, None, None, None)
            # A new fingerprint has no links yet, so it is what the worker picks up.
            stale = "SELECT count(*) FROM gallery_fingerprints WHERE links_revision IS DISTINCT FROM revision"
            assert await conn.scalar(text(stale)) == 1
            await conn.execute(text("UPDATE gallery_fingerprints SET links_revision = revision"))
            assert await conn.scalar(text(stale)) == 0

            link = (
                "INSERT INTO duplicate_links (gid_a, gid_b, tier, kind, redundant_gid, inside_gid) "
                "VALUES ({})"
            )
            assert not await _rejected(conn, link.format("1, 2, 'deletable', 'contained', 1, NULL"))
            assert not await _rejected(conn, link.format("1, 2, 'version', 'part_look', NULL, 2"))
            assert not await _rejected(conn, link.format("1, 2, 'review', 'title', NULL, NULL"))
            # Pairs are stored once, smaller gid first.
            assert await _rejected(conn, link.format("2, 1, 'version', 'near', NULL, NULL"))
            assert await _rejected(conn, link.format("1, 1, 'version', 'near', NULL, NULL"))
            assert await _rejected(conn, link.format("1, 2, 'certain', 'near', NULL, NULL"))
            # Only the deletable tier may name a redundant gallery, and only one of the pair.
            assert await _rejected(conn, link.format("1, 2, 'version', 'visual_dense', 1, NULL"))
            assert await _rejected(conn, link.format("1, 2, 'review', 'partial', 2, NULL"))
            assert await _rejected(conn, link.format("1, 2, 'deletable', 'contained', 3, NULL"))
            assert await _rejected(conn, link.format("1, 2, 'review', 'partial', NULL, 1"))
            assert await _rejected(conn, link.format("1, 2, 'version', 'part_look', NULL, 3"))

            decision = "INSERT INTO duplicate_decisions (gid_a, gid_b, verdict, source) VALUES ({})"
            assert not await _rejected(conn, decision.format("1, 2, 'distinct', 'migrated'"))
            assert not await _rejected(conn, decision.format("1, 2, 'same', 'user'"))
            assert await _rejected(conn, decision.format("2, 1, 'distinct', 'user'"))
            assert await _rejected(conn, decision.format("1, 2, 'maybe', 'user'"))
            assert await _rejected(conn, decision.format("1, 2, 'same', 'guess'"))
            await conn.execute(
                text("INSERT INTO duplicate_decisions (gid_a, gid_b, verdict) VALUES (1, 2, 'same')")
            )
            assert await conn.scalar(text("SELECT source FROM duplicate_decisions")) == "user"
            assert await _rejected(
                conn, "INSERT INTO duplicate_decisions (gid_a, gid_b, verdict) VALUES (1, 2, 'distinct')"
            )

            await conn.execute(
                text("INSERT INTO series_item_removals (series_id, gid) VALUES (:s, 700)"),
                {"s": series_id},
            )
            assert await _rejected(
                conn, f"INSERT INTO series_item_removals (series_id, gid) VALUES ({series_id}, 700)"
            )
            await conn.execute(
                text(
                    "INSERT INTO series_tombstones (match_key, member_gids) "
                    "VALUES ('s::artist::core', :members)"
                ),
                {"members": [700, 900]},
            )
            await conn.commit()

            # Deleting a gallery takes its fingerprint along.  What the user
            # decided is keyed by gid and stays: the removal, the tombstone and
            # the pair decision all outlive the gallery row.
            await conn.execute(text("DELETE FROM galleries WHERE id = :id"), {"id": gallery_id})
            await conn.commit()
            assert await conn.scalar(text("SELECT count(*) FROM gallery_fingerprints")) == 0
            assert await conn.scalar(text("SELECT count(*) FROM series_item_removals")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM series_tombstones")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM duplicate_decisions")) == 1
            # A removal belongs to its series and goes with it; a tombstone does not.
            await conn.execute(text("DELETE FROM series WHERE id = :id"), {"id": series_id})
            await conn.commit()
            assert await conn.scalar(text("SELECT count(*) FROM series_item_removals")) == 0
            assert await conn.scalar(text("SELECT count(*) FROM series_tombstones")) == 1

            await _run_migration(conn, schema_name, "downgrade")
            await conn.commit()
            assert await _tables(conn, schema_name) == []
            assert await _cloud_item_columns(conn, schema_name) == ["gid", "series_id"]
    finally:
        async with engine.connect() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            await conn.commit()
        await engine.dispose()


@pytest.mark.asyncio
async def test_models_round_trip_through_the_migrated_tables():
    db_url = get_settings().database_url
    try:
        engine = create_async_engine(db_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")

    schema_name = f"test_mig_0048_{uuid.uuid4().hex[:8]}"
    # A page key is crc32 << 32 | size folded into a signed 64-bit integer.
    page_keys = [-(1 << 63), -1, 1, (1 << 63) - 1]
    looks = bytes(range(32)) + bytes(32)
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
            await conn.execute(text(f"SET search_path TO {schema_name}, public"))
            await _create_referenced_tables(conn)
            await _run_migration(conn, schema_name, "upgrade")
            await conn.execute(text(f"SET search_path TO {schema_name}, public"))
            gallery_id = await conn.scalar(
                text("INSERT INTO galleries DEFAULT VALUES RETURNING id")
            )
            series_id = await conn.scalar(text("INSERT INTO series DEFAULT VALUES RETURNING id"))

            async with AsyncSession(bind=conn, expire_on_commit=False) as session:
                session.add_all([
                    GalleryFingerprint(
                        gallery_id=gallery_id,
                        algo=1,
                        source_sig="sig",
                        meta_sig="meta",
                        page_count=2,
                        page_keys=page_keys,
                        keys_exact=True,
                        looks=looks,
                        looks_count=1,
                        band_keys=[0, (15 << 16) | 0xFFFF],
                        title_keys=["p:some core", "a:other core"],
                        author_keys=["someone"],
                    ),
                    DuplicateLink(
                        gid_a=10, gid_b=20, tier="deletable", kind="contained",
                        redundant_gid=10, shared=12, a_in_b=1.0, b_in_a=0.5,
                    ),
                    DuplicateDecision(gid_a=10, gid_b=20, verdict="distinct", source="migrated"),
                    SeriesItemRemoval(series_id=series_id, gid=700),
                    SeriesTombstone(match_key="s::artist::core", member_gids=[700, 900]),
                    SeriesCloudItem(series_id=series_id, gid=900, source="manual"),
                    SeriesCloudItem(series_id=series_id, gid=901),
                ])
                await session.flush()
                session.expunge_all()

                fingerprint = await session.get(GalleryFingerprint, gallery_id)
                assert fingerprint is not None
                assert fingerprint.page_keys == page_keys
                assert fingerprint.looks == looks
                assert fingerprint.band_keys == [0, (15 << 16) | 0xFFFF]
                assert fingerprint.title_keys == ["p:some core", "a:other core"]
                assert fingerprint.author_skipped == []
                assert (fingerprint.revision, fingerprint.links_revision) == (1, None)

                found = (
                    await session.execute(
                        select(GalleryFingerprint.gallery_id).where(
                            GalleryFingerprint.page_keys.overlap([page_keys[0]])
                        )
                    )
                ).scalars().all()
                assert found == [gallery_id]

                link = await session.get(DuplicateLink, (10, 20))
                assert link is not None
                assert (link.tier, link.redundant_gid, link.inside_gid) == ("deletable", 10, None)
                assert (link.shared, link.a_in_b, link.b_in_a, link.coverage) == (12, 1.0, 0.5, None)
                decision = await session.get(DuplicateDecision, (10, 20))
                assert decision is not None
                assert (decision.verdict, decision.source) == ("distinct", "migrated")
                tombstone = (await session.execute(select(SeriesTombstone))).scalar_one()
                assert tombstone.member_gids == [700, 900]
                removal = await session.get(SeriesItemRemoval, (series_id, 700))
                assert removal is not None
                assert removal.removed_at is not None
                cloud = {
                    item.gid: item.source
                    for item in (await session.execute(select(SeriesCloudItem))).scalars()
                }
                assert cloud == {900: "manual", 901: "auto"}
            await conn.rollback()
    finally:
        async with engine.connect() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            await conn.commit()
        await engine.dispose()
