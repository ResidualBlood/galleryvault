#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from galleryvault.config import get_settings
from galleryvault.db.models import Gallery
from galleryvault.db.repositories.base import path_hash
from galleryvault.db.repositories.galleries_ingest import sync_storage_tier
from galleryvault.scripts.repair_cold_archives import (
    _resolve_cold_target,
    parse_cold_storage_info,
)
from galleryvault.services.cold_archive import resolve_archive_roots
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("repair_cbz_filenames")


async def repair_cbz_filenames(
    db_url: str,
    execute: bool,
    cold_root_override: Path | None = None,
    limit: int | None = None,
) -> dict[str, int]:
    configured_roots = resolve_archive_roots()

    logger.info(
        "Connecting to database: %s", db_url.split("@")[-1] if "@" in db_url else db_url
    )
    logger.info("Configured archive roots: %s", [str(r) for r in configured_roots])
    if cold_root_override:
        logger.info("Cold root override: %s", cold_root_override)
    logger.info(
        "Mode: %s",
        "EXECUTE (modifying disk & DB)" if execute else "DRY-RUN (read-only preview)",
    )

    engine = create_async_engine(db_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    total_scanned = 0
    cold_archived_count = 0
    needs_repair_count = 0
    repaired_count = 0
    skipped_missing_source = 0
    skipped_conflict = 0
    skipped_error = 0

    try:
        async with session_factory() as session:
            query = (
                select(Gallery)
                .where(Gallery.storage_path.isnot(None), Gallery.storage_path != "")
                .order_by(Gallery.id)
            )
            if limit:
                query = query.limit(limit)

            result = await session.execute(query)
            galleries = result.scalars().all()
            total_scanned = len(galleries)
            logger.info(
                "Found %d gallery records with non-empty storage_path", total_scanned
            )

            for gallery in galleries:
                raw_path = gallery.storage_path
                cold_info = parse_cold_storage_info(
                    raw_path,
                    configured_roots,
                    override_cold_root=cold_root_override,
                )
                if not cold_info:
                    continue

                cold_archived_count += 1
                cold_root, sub_or_inner, is_prefix = cold_info
                is_cbz = raw_path.lower().endswith(".cbz") or gallery.storage_type == "cbz"

                try:
                    old_p, new_p, expected_storage_path = _resolve_cold_target(
                        raw_path,
                        cold_root,
                        sub_or_inner,
                        is_prefix,
                        gallery=gallery,
                        is_cbz=is_cbz,
                    )
                except (ValueError, TypeError, OSError) as exc:
                    logger.warning(
                        "Failed to compute cold path for Gallery ID %d (gid=%s): %s",
                        gallery.id,
                        gallery.gid,
                        exc,
                    )
                    continue

                if expected_storage_path == raw_path:
                    continue

                needs_repair_count += 1

                logger.info(
                    "[NEEDS REPAIR] Gallery ID %d | GID %s\n  Old: %s\n  New: %s",
                    gallery.id,
                    gallery.gid,
                    raw_path,
                    expected_storage_path,
                )

                if not execute:
                    continue

                if old_p is None or new_p is None or not old_p.exists():
                    logger.warning(
                        "[SKIP: SOURCE MISSING] Gallery ID %d: source file not found on disk: %s",
                        gallery.id,
                        old_p if old_p is not None else raw_path,
                    )
                    skipped_missing_source += 1
                    continue

                if new_p.exists() and new_p != old_p:
                    logger.error(
                        "[SKIP: CONFLICT] Gallery ID %d: target file already exists on disk: %s",
                        gallery.id,
                        new_p,
                    )
                    skipped_conflict += 1
                    continue

                orig_storage_path = gallery.storage_path
                orig_path_hash = gallery.path_hash
                orig_storage_tier = getattr(gallery, "storage_tier", None)
                orig_cold_at = getattr(gallery, "cold_at", None)
                try:
                    new_p.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(old_p, new_p)
                except OSError as exc:
                    logger.error(
                        "[ERROR] Failed to rename on disk for Gallery ID %d (%s -> %s): %s",
                        gallery.id,
                        old_p,
                        new_p,
                        exc,
                    )
                    skipped_error += 1
                    continue

                try:
                    gallery.storage_path = expected_storage_path
                    gallery.path_hash = path_hash(new_p)
                    sync_storage_tier(
                        gallery,
                        new_p,
                        cold_roots=[cold_root] if isinstance(cold_root, Path) else None,
                    )
                    await session.commit()
                    repaired_count += 1
                    logger.info(
                        "[SUCCESS] Renamed on disk and committed DB for Gallery ID %d",
                        gallery.id,
                    )
                except Exception as exc:  # noqa: BLE001
                    try:
                        os.replace(new_p, old_p)
                    except OSError as revert_exc:
                        logger.error(
                            "[ERROR] Failed to revert rename for Gallery ID %d (%s -> %s): %s",
                            gallery.id,
                            new_p,
                            old_p,
                            revert_exc,
                        )
                    if hasattr(session, "rollback"):
                        await session.rollback()
                    gallery.storage_path = orig_storage_path
                    gallery.path_hash = orig_path_hash
                    gallery.storage_tier = orig_storage_tier
                    gallery.cold_at = orig_cold_at
                    logger.error(
                        "[ERROR] DB commit failed after rename for Gallery ID %d; reverted disk rename: %s",
                        gallery.id,
                        exc,
                    )
                    skipped_error += 1
    finally:
        await engine.dispose()

    summary = {
        "total_scanned": total_scanned,
        "cold_archived": cold_archived_count,
        "needs_repair": needs_repair_count,
        "repaired": repaired_count,
        "skipped_missing_source": skipped_missing_source,
        "skipped_conflict": skipped_conflict,
        "skipped_error": skipped_error,
    }

    logger.info("================ Summary ================")
    logger.info("Total galleries scanned:    %d", total_scanned)
    logger.info("Cold archived galleries:    %d", cold_archived_count)
    logger.info("Galleries needing repair:   %d", needs_repair_count)
    if execute:
        logger.info("Successfully repaired:      %d", repaired_count)
        logger.info("Skipped (source missing):   %d", skipped_missing_source)
        logger.info("Skipped (target conflict):  %d", skipped_conflict)
        logger.info("Skipped (disk error):       %d", skipped_error)
    else:
        logger.info("Run with --execute to perform atomic rename and update DB.")
    logger.info("=========================================")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Repair cold archive CBZ filenames truncated by old 80-character limit."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--execute",
        action="store_true",
        help="Execute disk rename and commit DB changes. Without this flag, runs in dry-run mode.",
    )
    group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Preview changes without modifying disk or DB (default).",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="Database URL (defaults to DATABASE_URL env var or Settings.database_url).",
    )
    parser.add_argument(
        "--cold-root",
        type=str,
        default=None,
        help="Override cold archive root path.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of galleries to process.",
    )

    args = parser.parse_args()
    execute = bool(args.execute)

    settings = get_settings()
    db_url = args.db_url or os.environ.get("DATABASE_URL") or settings.database_url
    if db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    cold_root_override = Path(args.cold_root).resolve() if args.cold_root else None

    asyncio.run(
        repair_cbz_filenames(
            db_url=db_url,
            execute=execute,
            cold_root_override=cold_root_override,
            limit=args.limit,
        )
    )


if __name__ == "__main__":
    main()
