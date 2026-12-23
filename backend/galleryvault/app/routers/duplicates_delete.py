"""``POST /api/library/duplicates/delete`` (docs/specs/dedup-series.md §8.5, §13)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ...services.dedup.deletion import InvalidDeleteRequest, delete_redundant
from ..dependencies import get_task_manager
from ..state import app_state

router = APIRouter()


class DuplicateDeleteItem(BaseModel):
    gid: int
    keeper_gid: int


class DuplicateDeleteRequest(BaseModel):
    items: list[DuplicateDeleteItem]
    remove_favorite: bool = False


@router.post("/api/library/duplicates/delete")
async def delete_duplicates(body: DuplicateDeleteRequest) -> dict[str, object]:
    session_factory = app_state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database not available")
    started = datetime.now(UTC).isoformat()
    try:
        outcomes = await delete_redundant(
            session_factory,
            [(item.gid, item.keeper_gid) for item in body.items],
            remove_favorite=body.remove_favorite,
        )
    except InvalidDeleteRequest as exc:
        raise HTTPException(
            status_code=422, detail={"code": "invalid_request", "message": str(exc)}
        ) from None

    results: list[dict[str, object]] = []
    for outcome in outcomes:
        result: dict[str, object] = {
            "gid": outcome.gid,
            "keeper_gid": outcome.keeper_gid,
            "status": outcome.status,
            "reason": outcome.reason,
        }
        if outcome.detail is not None:
            result["detail"] = outcome.detail
        results.append(result)
    counts = {
        status: sum(1 for outcome in outcomes if outcome.status == status)
        for status in ("deleted", "rejected", "failed")
    }
    get_task_manager().record_task(
        "gallery-delete",
        started,
        datetime.now(UTC).isoformat(),
        "failed" if counts["failed"] else "success",
        reason=(
            f"duplicates deleted {counts['deleted']}, refused {counts['rejected']}, "
            f"failed {counts['failed']}"
        ),
        done=counts["deleted"],
        total=len(results),
    )
    return {"results": results, **counts}
