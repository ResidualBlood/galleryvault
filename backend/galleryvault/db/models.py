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
    __tablename__ = "favorite_duplicate_ignores"
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    title: Mapped[str | None] = mapped_column(Text)
    gids: Mapped[list[int] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DuplicateRecord(Base):
    __tablename__ = "duplicate_records"
    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="open")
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
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    looks_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("idx_gallery_fingerprints_page_keys", "page_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_size_pairs", "size_pairs", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_band_keys", "band_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_title_keys", "title_keys", postgresql_using="gin"),
        Index("idx_gallery_fingerprints_author_keys", "author_keys", postgresql_using="gin"),
        {"postgresql_with": {"fillfactor": 70}},
    )


class DuplicateLink(Base):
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
    __tablename__ = "series_tombstones"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    match_key: Mapped[str] = mapped_column(String(512), nullable=False)
    member_gids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), server_default=text("'{}'::bigint[]"), nullable=False
    )
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
