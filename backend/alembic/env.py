import asyncio
import logging
import os
from logging.config import fileConfig

from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from galleryvault.config import get_settings
from galleryvault.db.models import Base

logger = logging.getLogger(__name__)

ADVISORY_LOCK_KEY = 0x47564D4947524154
LOCK_TIMEOUT_ENV = "GALLERYVAULT_MIGRATION_LOCK_TIMEOUT"
DEFAULT_LOCK_TIMEOUT_SECONDS = 120.0

config = context.config
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
if config.config_file_name:
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def _lock_timeout_seconds() -> float:
    raw = os.environ.get(LOCK_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_LOCK_TIMEOUT_SECONDS
    try:
        seconds = float(raw)
    except ValueError as exc:
        raise RuntimeError(
            f"Migration lock timeout ({LOCK_TIMEOUT_ENV}={raw!r}) must be a number"
        ) from exc
    if seconds <= 0:
        raise RuntimeError(
            f"Migration lock timeout ({LOCK_TIMEOUT_ENV}={raw!r}) must be positive"
        )
    return seconds


def _advisory_lock_sql() -> str:
    return f"SELECT pg_advisory_lock({ADVISORY_LOCK_KEY})"


def _advisory_unlock_sql() -> str:
    return f"SELECT pg_advisory_unlock({ADVISORY_LOCK_KEY})"


def _is_timeout_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "statement timeout" in message or "lock timeout" in message


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    lock_timeout_ms = max(1, int(_lock_timeout_seconds() * 1000))
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={
            "server_settings": {
                "lock_timeout": str(lock_timeout_ms),
                "statement_timeout": str(lock_timeout_ms),
            }
        },
    )

    async def run() -> None:
        async with connectable.connect() as connection:
            try:
                await connection.execute(text(_advisory_lock_sql()))
            except Exception as exc:
                if _is_timeout_error(exc):
                    raise RuntimeError(
                        "Timed out waiting for the migration advisory lock "
                        f"after {lock_timeout_ms / 1000:g}s (lock timeout; "
                        f"set {LOCK_TIMEOUT_ENV} to change the wait cap)"
                    ) from exc
                raise
            try:
                await connection.execute(text("RESET statement_timeout"))
                await connection.execute(text("RESET lock_timeout"))
                await connection.commit()
                await connection.run_sync(
                    lambda conn: context.configure(
                        connection=conn, target_metadata=target_metadata
                    )
                )
                async with connection.begin():
                    await connection.run_sync(lambda conn: context.run_migrations())
            finally:
                try:
                    await connection.execute(text(_advisory_unlock_sql()))
                    await connection.commit()
                except Exception:
                    logger.warning(
                        "Failed to release alembic advisory lock", exc_info=True
                    )

    asyncio.run(run())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
