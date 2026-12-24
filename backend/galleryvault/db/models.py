from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..redaction import mask_sensitive


class RedactedText(TypeDecorator[str]):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        return mask_sensitive(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        return mask_sensitive(value)


class Base(DeclarativeBase):
    pass


class Gallery(Base):
    __tablename__ = "galleries"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    gid: Mapped[int | None] = mapped_column(BigInteger)
    token: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    title_jpn: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(32))
    uploader: Mapped[str | None] = mapped_column(String(128))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    file_count: Mapped[int | None] = mapped_column(Integer)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    rating: Mapped[float | None] = mapped_column(Float)
    expunged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    storage_type: Mapped[str] = mapped_column(String(16))
    storage_path: Mapped[str] = mapped_column(Text)
    # Hot/cold is a storage location, not a format: ``storage_type`` keeps
    # describing the on-disk shape (``cbz``/``folder``) in both tiers.
    storage_tier: Mapped[str] = mapped_column(
        String(8), default="hot", server_default=text("'hot'"), nullable=False
    )
    cold_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    path_hash: Mapped[str] = mapped_column(String(64))
    storage_mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    storage_size: Mapped[int | None] = mapped_column(BigInteger)
    storage_signature: Mapped[str] = mapped_column(String(64))
    image_quality: Mapped[str | None] = mapped_column(String(16))
    local_rating: Mapped[int | None] = mapped_column(Integer)
    local_note: Mapped[str | None] = mapped_column(Text)
    cover_path: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None] = mapped_column(Integer)
    source_meta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tags_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    category_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True
    )
    __table_args__ = (
        Index("idx_galleries_gid", "gid", unique=True, postgresql_where=text("gid IS NOT NULL")),
        Index("idx_galleries_path_hash", "path_hash", unique=True),
        Index("idx_galleries_tags_synced_at", "tags_synced_at"),
        Index("idx_galleries_storage_type", "storage_type"),
        Index(
            "idx_galleries_storage_tier_cold",
            "id",
            postgresql_where=text("storage_tier = 'cold'"),
        ),
        Index("idx_galleries_posted_at", "posted_at"),
        Index("idx_galleries_rating", "rating"),
        Index("idx_galleries_page_count", "page_count"),
        Index("idx_galleries_file_size", "file_size"),
        Index("idx_galleries_trashed", "trashed"),
        Index("idx_galleries_expunged", "expunged"),
        Index(
            "ix_gallery_storage_path_like",
            "storage_path",
            postgresql_using="btree",
            postgresql_ops={"storage_path": "text_pattern_ops"},
        ),
        # Full-text and trigram title indexes are created by migrations 0001 /
        # 0015; declaring them here keeps autogenerate from dropping them.  The
        # FTS expression must stay byte-identical to what PostgreSQL stores in
        # pg_get_indexdef, otherwise autogenerate reports a changed index.
        Index(
            "idx_galleries_title_fts",
            text(
                "to_tsvector('simple'::regconfig, "
                "(COALESCE(title, ''::text) || ' '::text) "
                "|| COALESCE(title_jpn, ''::text))"
            ),
            postgresql_using="gin",
        ),
        Index(
            "idx_galleries_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
        Index(
            "idx_galleries_title_jpn_trgm",
            "title_jpn",
            postgresql_using="gin",
            postgresql_ops={"title_jpn": "gin_trgm_ops"},
        ),
        CheckConstraint(
            "local_rating IS NULL OR (local_rating >= 1 AND local_rating <= 5)",
            name="ck_galleries_local_rating",
        ),
        CheckConstraint(
            "storage_tier IN ('hot', 'cold')",
            name="ck_galleries_storage_tier",
        ),
    )


class GalleryPage(Base):
    __tablename__ = "gallery_pages"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    gallery_id: Mapped[int] = mapped_column(ForeignKey("galleries.id", ondelete="CASCADE"))
    page_index: Mapped[int] = mapped_column(Integer)
    member_name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(16))
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint("gallery_id", "page_index"),
        Index("idx_gallery_pages_gallery_id", "gallery_id"),
    )


class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("namespace", "name"),
        Index(
            "idx_tags_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )


class GalleryTag(Base):
    __tablename__ = "gallery_tags"
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    __table_args__ = (Index("idx_gallery_tags_tag_id", "tag_id", "gallery_id"),)


class DownloadTask(Base):
    __tablename__ = "download_tasks"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    gid: Mapped[int] = mapped_column(BigInteger)
    token: Mapped[str] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    title_jpn: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    mode: Mapped[str | None] = mapped_column(String(32))
    category: Mapped[str | None] = mapped_column(String(32))
    quality: Mapped[str | None] = mapped_column(String(16))
    archive_fallback: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    archive_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    archive_error: Mapped[str | None] = mapped_column(RedactedText, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=10)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_pages: Mapped[int | None] = mapped_column(Integer)
    current_page: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(RedactedText)
    target_path: Mapped[str | None] = mapped_column(Text)
    # B2/T2.1: download success is only reported after the gallery is in the
    # library. ``status='downloading' AND ingest_status='pending'`` means the
    # files are on disk and the DB-driven ingest pump still has to import them.
    ingest_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ingest_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index(
            "idx_download_tasks_active_gid",
            "gid",
            unique=True,
            postgresql_where=text("status IN ('pending', 'downloading')"),
        ),
        Index("idx_download_tasks_status_id", "status", text("id DESC")),
        Index(
            "idx_download_tasks_ingest_pending",
            "id",
            postgresql_where=text("ingest_status = 'pending'"),
        ),
        # Created by migration 0001; declared here so autogenerate keeps them.
        Index("idx_download_tasks_gid", "gid"),
        Index("idx_download_tasks_status", "status"),
        CheckConstraint(
            "status IN ('pending', 'downloading', 'success', 'failed', 'cancelled')",
            name="ck_download_task_status",
        ),
        CheckConstraint(
            "ingest_status IS NULL OR ingest_status IN ('pending', 'done', 'failed')",
            name="ck_download_task_ingest_status",
        ),
        CheckConstraint("max_retries BETWEEN 0 AND 10", name="ck_download_task_max_retries"),
    )


class FavoritesMonitor(Base):
    __tablename__ = "favorites_monitor"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    favcat: Mapped[int] = mapped_column(Integer, unique=True)
    name: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    mode: Mapped[str] = mapped_column(String(16), default="incremental")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    poll_interval_seconds: Mapped[int] = mapped_column(Integer, default=43200)


class GalleryUpdate(Base):
    """A local gallery superseded by a re-uploaded (newer) ExHentai version.

    ExHentai re-uploads move a gallery to a new gid and the favorites entry
    follows it; the older local copy is detected by matching its normalized
    title against the favorites list.  ``status``: ``pending`` -> ``downloading``
    -> ``failed``/``ignored``.  Rows cascade-delete with their gallery, so a
    finished update disappears from the page automatically.  ``failed`` and
    ``ignored`` rows stay and make re-scans idempotent.
    """

    __tablename__ = "gallery_updates"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), nullable=False
    )
    old_gid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    new_gid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    new_token: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    favcat: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    download_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("download_tasks.id", ondelete="SET NULL"), nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(RedactedText)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("gallery_id", "new_gid"),
        Index("idx_gallery_updates_status", "status", "id"),
    )


class FavoriteItem(Base):
    __tablename__ = "favorite_items"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    favcat: Mapped[int] = mapped_column(Integer, nullable=False)
    gid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    token: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    thumb: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("favcat", "gid"),
        Index("idx_favorite_items_gid", "gid"),
    )


class GalleryMetadata(Base):
    """Cached ExHentai metadata for a gid, filled from the gdata batch API.

    Lets a gallery scanned onto disk reuse tags/title/category/posted without
    another per-gallery ExHentai fetch: ingest and tag-sync look here first.
    """

    __tablename__ = "gallery_metadata"
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    title_jpn: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(32))
    uploader: Mapped[str | None] = mapped_column(String(128))
    file_count: Mapped[int | None] = mapped_column(Integer)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    rating: Mapped[float | None] = mapped_column(Float)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expunged: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_gid: Mapped[int | None] = mapped_column(BigInteger)
    newer_gid: Mapped[int | None] = mapped_column(BigInteger)
    is_replaced: Mapped[bool] = mapped_column(Boolean, default=False)
    tags: Mapped[list[Any] | None] = mapped_column(JSONB)
    thumb: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LocalList(Base):
    __tablename__ = "local_lists"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LocalListItem(Base):
    __tablename__ = "local_list_items"
    list_id: Mapped[int] = mapped_column(
        ForeignKey("local_lists.id", ondelete="CASCADE"), primary_key=True
    )
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True
    )
    __table_args__ = (Index("idx_local_list_items_gallery_id", "gallery_id"),)


class DuplicateIgnore(Base):
    """User-marked duplicate groups that should not be reported again.

    Keyed by the group key (``artist|normalized_title``) produced by the
    duplicate scan, so the manager can hide false positives permanently.
    """

    __tablename__ = "favorite_duplicate_ignores"
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    title: Mapped[str | None] = mapped_column(Text)
    gids: Mapped[list[int] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DuplicateRecord(Base):
    """One duplicate-copy group detected by a library scan (one row per gid).

    ``copies`` holds every physical copy of the gallery (path, title, page
    count, size, posted date, tags...) so the cleanup page can show them all and
    let the user pick which copy to keep.
    """

    __tablename__ = "duplicate_records"
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | dismissed | resolved
    policy: Mapped[str] = mapped_column(String(24), default="keep_first")
    winner_path: Mapped[str | None] = mapped_column(Text)
    copies: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DuplicateGroup(Base):
    """One duplicate group per kind, reconciled from every duplicate scan.

    ``member_gids`` is the stable identity (sorted) and ``legacy_keys`` keeps the
    keys a group was known by before upstream versions/merges changed its
    display key, so a dismissed group can be re-recognised after key drift.
    ``present`` records whether the latest scan of that kind still found the
    group; dismissed groups that disappear are kept with ``present=false``
    instead of being deleted, so they stay dismissed when they return.
    """

    __tablename__ = "duplicate_groups"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('same_gid', 'cross_gid', 'favorites')",
            name="ck_duplicate_groups_kind",
        ),
        CheckConstraint(
            "status IN ('open', 'dismissed')",
            name="ck_duplicate_groups_status",
        ),
        UniqueConstraint("kind", "group_key", name="uq_duplicate_groups_kind_key"),
        Index("idx_duplicate_groups_kind_status_present", "kind", "status", "present"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    group_key: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), server_default=text("'open'"), nullable=False
    )
    member_gids: Mapped[list[int]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False
    )
    legacy_keys: Mapped[list[str]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(Text)
    artist: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    present: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true"), nullable=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GalleryFingerprint(Base):
    """What a gallery's content looks like, and the keys candidates are found by.

    docs/specs/dedup-series.md §4.1.  Written only by the dedup worker.
    ``page_keys`` holds one ``gallery_dedup.page_key`` per page (signed 64-bit),
    ``looks`` 32 bytes per page in reading order (zero-filled where no thumbnail
    was hashed; ``looks_count`` says how many were).  ``revision`` goes up when
    anything a relation depends on changes; the gallery's links are stale while
    ``links_revision`` differs from it.
    """

    __tablename__ = "gallery_fingerprints"
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True
    )
    algo: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    source_sig: Mapped[str] = mapped_column(String(64), nullable=False)
    meta_sig: Mapped[str] = mapped_column(String(32), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, server_default=text("0"), nullable=False)
    page_keys: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), server_default=text("'{}'::bigint[]"), nullable=False
    )
    keys_exact: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    size_pairs: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), server_default=text("'{}'::bigint[]"), nullable=False
    )
    looks: Mapped[bytes] = mapped_column(
        LargeBinary, server_default=text("'\\x'::bytea"), nullable=False
    )
    looks_count: Mapped[int] = mapped_column(Integer, server_default=text("0"), nullable=False)
    band_keys: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), server_default=text("'{}'::integer[]"), nullable=False
    )
    title_keys: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False
    )
    author_keys: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False
    )
    author_skipped: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False
    )
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"), nullable=False)
    links_revision: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(String(32))
    #: when the evidence was last checked; a failed read is retried an interval
    #: after it.  No ``onupdate``: only the fingerprint writer sets it.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    #: when the cached thumbnails were last all looked at
    looks_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("idx_gallery_fingerprints_page_keys", "page_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_size_pairs", "size_pairs", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_band_keys", "band_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_title_keys", "title_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_author_keys", "author_keys", postgresql_using="gin"),
        # No index on revision / links_revision and a fillfactor below 100: the
        # two counters change on every recompute and must stay heap-only updates
        # (docs/specs/dedup-series.md §4.1).
        {"postgresql_with": {"fillfactor": 70}},
    )


class DuplicateLink(Base):
    """The relation between two gids as last computed (``gid_a < gid_b``).

    docs/specs/dedup-series.md §4.1.  Keyed by gid, without a foreign key: a
    favourite that only exists in the cloud can be one side of a pair.  A
    recompute replaces the rows of one gid; it never touches
    ``duplicate_decisions``.
    """

    __tablename__ = "duplicate_links"
    gid_a: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    gid_b: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tier: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    redundant_gid: Mapped[int | None] = mapped_column(BigInteger)
    inside_gid: Mapped[int | None] = mapped_column(BigInteger)
    shared: Mapped[int] = mapped_column(Integer, server_default=text("0"), nullable=False)
    a_in_b: Mapped[float] = mapped_column(REAL, server_default=text("0"), nullable=False)
    b_in_a: Mapped[float] = mapped_column(REAL, server_default=text("0"), nullable=False)
    looks_matched: Mapped[int] = mapped_column(
        Integer, server_default=text("0"), nullable=False
    )
    coverage: Mapped[float | None] = mapped_column(REAL)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        CheckConstraint("gid_a < gid_b", name="ck_duplicate_links_order"),
        CheckConstraint(
            "tier IN ('deletable', 'version', 'review')", name="ck_duplicate_links_tier"
        ),
        # Only byte evidence may name a gallery redundant (spec §3.2).
        CheckConstraint(
            "redundant_gid IS NULL "
            "OR (tier = 'deletable' AND redundant_gid IN (gid_a, gid_b))",
            name="ck_duplicate_links_redundant",
        ),
        CheckConstraint(
            "inside_gid IS NULL OR (tier = 'version' AND inside_gid IN (gid_a, gid_b))",
            name="ck_duplicate_links_inside",
        ),
        Index("idx_duplicate_links_gid_b", "gid_b"),
    )


class DuplicateDecision(Base):
    """What the user decided about one pair of gids (``gid_a < gid_b``).

    docs/specs/dedup-series.md §6.1.  The only record of "ignored": both
    duplicate engines read it, so switching engines cannot bring a dismissed
    pair back.  ``source='migrated'`` marks rows imported from dismissed
    ``duplicate_groups`` rows.
    """

    __tablename__ = "duplicate_decisions"
    gid_a: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    gid_b: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(
        String(16), server_default=text("'user'"), nullable=False
    )
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        CheckConstraint("gid_a < gid_b", name="ck_duplicate_decisions_order"),
        CheckConstraint(
            "verdict IN ('distinct', 'same')", name="ck_duplicate_decisions_verdict"
        ),
        CheckConstraint(
            "source IN ('user', 'migrated')", name="ck_duplicate_decisions_source"
        ),
        Index("idx_duplicate_decisions_gid_b", "gid_b"),
    )


class AppConfig(Base):
    __tablename__ = "app_config"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True
    )


class ReadingProgress(Base):
    __tablename__ = "reading_progress"
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True
    )
    current_page: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True
    )


class OnlineReadingProgress(Base):
    """Reading progress for online galleries that have no ``galleries`` row.

    Keyed by ExHentai ``gid`` (no foreign key: the gallery may never be
    downloaded). ``thumb`` is the gallery thumbnail from EH metadata; resolved
    page-image URLs are request-scoped and deliberately not persisted.
    """

    __tablename__ = "online_reading_progress"
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    token: Mapped[str] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    thumb: Mapped[str | None] = mapped_column(Text)
    current_page: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    __table_args__ = (Index("idx_online_reading_progress_updated", "updated_at"),)


class ReadingHistory(Base):
    __tablename__ = "reading_history"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    gallery_id: Mapped[int] = mapped_column(ForeignKey("galleries.id", ondelete="CASCADE"))
    current_page: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    last_read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    __table_args__ = (
        UniqueConstraint("gallery_id"),
        Index("idx_reading_history_last_read", "last_read_at"),
    )


class FavoritesCheckLog(Base):
    __tablename__ = "favorites_check_logs"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    favcat: Mapped[int] = mapped_column(Integer, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    discovered_gids: Mapped[list[int]] = mapped_column(JSON, default=list)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    error_message: Mapped[str | None] = mapped_column(RedactedText)
    __table_args__ = (Index("idx_favorites_check_logs_category", "favcat", "checked_at"),)


class DownloadAttempt(Base):
    __tablename__ = "download_attempts"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("download_tasks.id", ondelete="CASCADE"))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    error_message: Mapped[str | None] = mapped_column(RedactedText)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("idx_download_attempts_task", "task_id"),)


class BackgroundJob(Base):
    """Persistent background-work queue (thumbnail generation, tag sync).

    Replaces the in-memory ``asyncio.Queue`` workers so queued work survives a
    restart and (later) multiple processes can safely claim jobs.  One row per
    (``job_type``, ``gallery_id``); ``status`` is ``pending`` or ``claimed``.
    ``lease_until`` expires a claimed row back into ``pending`` when the worker
    that took it died.  ``attempts`` counts tag-sync network retries; completed
    rows are deleted to keep the table small.
    """

    __tablename__ = "background_jobs"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(32))
    gallery_id: Mapped[int] = mapped_column(ForeignKey("galleries.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    __table_args__ = (
        UniqueConstraint("job_type", "gallery_id"),
        Index("idx_background_jobs_claim", "job_type", "status", "next_attempt_at", "id"),
    )


class TaskRun(Base):
    """Durable ledger of task executions (one row per run).

    In-memory task states disappear on restart and ``background_jobs`` is a
    queue (completed rows are deleted), so neither can back the Logs page or
    answer "was this task running when the process died?".  A run starts as
    ``running``; at most one row per ``name`` may be running (partial unique
    index), which makes stale-state detection a single query.  ``run_id`` is
    unique per row so a restart cannot overwrite the previous run's row.

    ``payload`` carries task-specific detail (corrupt ids, categories, ...)
    and is bounded by :class:`~galleryvault.db.repositories.task_runs.TaskRunRepository`
    at 256 KiB with a ``truncated`` marker.
    """

    __tablename__ = "task_runs"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(48), nullable=False)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="running", server_default=text("'running'"), nullable=False
    )
    stage: Mapped[str | None] = mapped_column(String(32))
    cancellable: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    done: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    total: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    last_error: Mapped[str | None] = mapped_column(RedactedText)
    reason: Mapped[str | None] = mapped_column(RedactedText)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'success', 'failed', 'cancelled', 'interrupted')",
            name="ck_task_runs_status",
        ),
        UniqueConstraint("name", "run_id", name="uq_task_runs_name_run_id"),
        Index(
            "idx_task_runs_running_name",
            "name",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("idx_task_runs_name_completed", "name", text("completed_at DESC")),
    )


class Series(Base):
    __tablename__ = "series"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    match_key: Mapped[str | None] = mapped_column(String(512), unique=True, nullable=True)
    name_manual: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SeriesItem(Base):
    __tablename__ = "series_items"
    series_id: Mapped[int] = mapped_column(
        ForeignKey("series.id", ondelete="CASCADE"), nullable=False
    )
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True, nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), default="auto", server_default=text("'auto'"))
    __table_args__ = (Index("idx_series_items_series_id", "series_id"),)


class SeriesExclusion(Base):
    __tablename__ = "series_exclusions"
    gallery_id: Mapped[int] = mapped_column(
        ForeignKey("galleries.id", ondelete="CASCADE"), primary_key=True, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SeriesCloudItem(Base):
    __tablename__ = "series_cloud_items"
    series_id: Mapped[int] = mapped_column(
        ForeignKey("series.id", ondelete="CASCADE"), primary_key=True
    )
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # 'manual' rows survive a rebuild (docs/specs/dedup-series.md §6.2).
    source: Mapped[str] = mapped_column(
        String(16), default="auto", server_default=text("'auto'"), nullable=False
    )
    __table_args__ = (
        Index("idx_series_cloud_items_series_id", "series_id"),
        Index("idx_series_cloud_items_gid", "gid"),
    )


class SeriesCloudExclusion(Base):
    __tablename__ = "series_cloud_exclusions"
    series_id: Mapped[int] = mapped_column(
        ForeignKey("series.id", ondelete="CASCADE"), primary_key=True
    )
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        Index("idx_series_cloud_exclusions_series_id", "series_id"),
        Index("idx_series_cloud_exclusions_gid", "gid"),
    )


class SeriesItemRemoval(Base):
    """A gid the user took out of one series (docs/specs/dedup-series.md §6.2).

    A rebuild never puts it back into that series; other series are unaffected
    (``series_exclusions`` stays the "no automatic series at all" list).  Keyed
    by gid without a gallery foreign key, so the record outlives the gallery
    row: a version update or a re-download creates a new row for the work.
    """

    __tablename__ = "series_item_removals"
    series_id: Mapped[int] = mapped_column(
        ForeignKey("series.id", ondelete="CASCADE"), primary_key=True
    )
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    removed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (Index("idx_series_item_removals_gid", "gid"),)


class SeriesTombstone(Base):
    """An automatic series the user deleted (docs/specs/dedup-series.md §6.2).

    ``member_gids`` holds the gids of every member at deletion time, local and
    cloud-only alike.  A rebuild skips a cluster that shares members with the
    tombstone and either has the same ``match_key`` or consists mostly of them;
    a cluster sharing no member is never skipped.  No foreign keys: the series
    row is gone and the galleries may be deleted later.
    """

    __tablename__ = "series_tombstones"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    match_key: Mapped[str] = mapped_column(String(512), nullable=False)
    member_gids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), server_default=text("'{}'::bigint[]"), nullable=False
    )
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
