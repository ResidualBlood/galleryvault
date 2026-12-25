from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import ARRAY, Text, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AppConfig
from .base import BaseRepository


class SettingsRepository(BaseRepository[AppConfig]):
    KEY = "user_settings"
    EXTRA_KEY = "runtime_auth"

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, AppConfig)

    async def get(self) -> dict[str, Any]:
        row = await self.get_by_id(self.KEY)
        return dict(row.value) if row and row.value else {}

    @staticmethod
    def patch_statement(changes: Mapping[str, Any], remove: Sequence[str] = ()) -> Any:
        stmt = insert(AppConfig).values(key=SettingsRepository.KEY, value=dict(changes))
        merged = AppConfig.value.concat(stmt.excluded.value)
        removed = [str(key) for key in remove]
        if removed:
            merged = merged.self_group().op("-")(literal(removed, type_=ARRAY(Text)))
        return stmt.on_conflict_do_update(
            index_elements=[AppConfig.key],
            set_={"value": merged, "updated_at": func.now()},
        )

    async def patch(self, changes: Mapping[str, Any], remove: Sequence[str] = ()) -> None:
        if not changes and not remove:
            return
        await self.session.execute(self.patch_statement(changes, remove))

    async def get_for_update(self) -> dict[str, Any]:
        await self.session.execute(
            insert(AppConfig)
            .values(key=self.KEY, value={})
            .on_conflict_do_nothing(index_elements=[AppConfig.key])
        )
        stmt = (
            select(AppConfig)
            .where(AppConfig.key == self.KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return dict(row.value) if row is not None and row.value else {}

    async def replace_all(self, value: dict[str, Any]) -> None:
        row = await self.get_by_id(self.KEY)
        if row is None:
            self.session.add(AppConfig(key=self.KEY, value=value))
        else:
            row.value = value
        await self.flush()

    async def save_extra(self, value: dict[str, Any]) -> None:
        row = await self.get_by_id(self.EXTRA_KEY)
        if row is None:
            self.session.add(AppConfig(key=self.EXTRA_KEY, value=value))
        else:
            merged = dict(row.value or {})
            merged.update(value)
            row.value = merged
        await self.flush()

    async def get_extra(self) -> dict[str, Any]:
        row = await self.get_by_id(self.EXTRA_KEY)
        return dict(row.value) if row and row.value else {}

async def patch_settings(repo: Any, changes: Mapping[str, Any], remove: Sequence[str] = ()) -> None:
    patcher = getattr(repo, "patch", None)
    if callable(patcher):
        await patcher(changes, remove=remove)
        return
    merged = {**(await repo.get()), **changes}
    for key in remove:
        merged.pop(key, None)
    await repo.save(merged)
