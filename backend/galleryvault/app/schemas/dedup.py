"""Response of the content engine's status (docs/specs/dedup-series.md §8.2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class DedupProgress(BaseModel):
    galleries: int
    fingerprints: int
    fingerprints_stale: int
    links_stale: int
    errors: int
    errors_retrying: int
    look_complete: int
    running: bool


class DedupSkippedAuthor(BaseModel):
    author: str
    galleries: int


class DedupNomination(BaseModel):
    author_block_limit: int
    skipped_galleries: int
    skipped_authors: list[DedupSkippedAuthor]


class DedupLinkTiers(BaseModel):
    deletable: int
    version: int
    review: int


class DedupVerify(BaseModel):
    status: Literal["none", "running", "passed", "failed"]
    completed_at: str | None
    deletable_checked: int
    deletable_failed: int
    dismissed_groups: int
    dismissed_pairs_missing: int
    links: DedupLinkTiers
    by_kind: dict[str, int]


class DedupWorker(BaseModel):
    """The worker subprocess as the backend sees it."""

    alive: bool
    #: crashes in a row
    failures: int
    last_error: str | None
    #: when it is started again after a crash
    retry_at: str | None


class DedupEngineStatus(BaseModel):
    engine: str
    saved_engine: str
    fallback_reasons: list[str]
    worker_enabled: bool
    ready: bool
    blockers: list[str]
    progress: DedupProgress
    nomination: DedupNomination
    verify: DedupVerify
    imported: bool
    worker: DedupWorker
