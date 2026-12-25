from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db.models import AppConfig
from ..db.repository import SettingsRepository
from ..db.session import safe_transaction

TOKEN_HASH_KEY = "api_token_hash"
TOKEN_CREATED_AT_KEY = "api_token_created_at"

_TOKEN_BYTES = 32


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: str, stored_hash: Any) -> bool:
    if not isinstance(stored_hash, str) or not stored_hash:
        return False
    return hmac.compare_digest(stored_hash, hash_token(token))


async def lock_runtime_auth(session: Any) -> None:
    execute = getattr(session, "execute", None)
    if execute is None:
        return
    await execute(
        pg_insert(AppConfig)
        .values(key=SettingsRepository.EXTRA_KEY, value={})
        .on_conflict_do_nothing(index_elements=[AppConfig.key])
    )
    statement = (
        select(AppConfig)
        .where(AppConfig.key == SettingsRepository.EXTRA_KEY)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    await execute(statement)


async def save_runtime_auth(
    session: Any,
    values: dict[str, Any],
    *,
    repository: Any | None = None,
) -> None:
    async with safe_transaction(session):
        await lock_runtime_auth(session)
        repo = repository if repository is not None else SettingsRepository(session)
        await repo.save_extra(values)


async def _read_extra(session: Any | None = None) -> dict[str, Any]:
    if session is not None:
        return await SettingsRepository(session).get_extra()
    from ..app.state import app_state

    factory = app_state.session_factory
    if factory is None:
        return {}
    async with factory() as db_session:
        return await SettingsRepository(db_session).get_extra()


async def load_token_metadata(session: Any | None = None) -> dict[str, Any]:
    extra = await _read_extra(session)
    stored_hash = extra.get(TOKEN_HASH_KEY)
    configured = isinstance(stored_hash, str) and bool(stored_hash)
    return {
        "configured": configured,
        "created_at": extra.get(TOKEN_CREATED_AT_KEY) if configured else None,
        "token_hash": stored_hash if configured else None,
    }


async def create_token(session: Any) -> str:
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    record = {
        TOKEN_HASH_KEY: hash_token(token),
        TOKEN_CREATED_AT_KEY: datetime.now(UTC).isoformat(),
    }
    await save_runtime_auth(session, record)
    return token


async def revoke_token(session: Any) -> None:
    await save_runtime_auth(session, {
        TOKEN_HASH_KEY: None,
        TOKEN_CREATED_AT_KEY: None,
    })
