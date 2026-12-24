import functools
import json
import logging
import os
import secrets
from pathlib import Path

from pydantic import Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


DEDUP_ENGINES = ("title", "content")


class Settings(BaseSettings):
    database_url: str = (
        "postgresql+asyncpg://galleryvault:galleryvault@db:5432/galleryvault"
    )
    database_pool_size: int = 30
    database_max_overflow: int = 10
    database_pool_timeout: int = 30
    # Connection-level PostgreSQL guards, in milliseconds, applied through
    # ``connect_args["server_settings"]`` at connect time.  0 disables the cap
    # (PostgreSQL semantics).  The API keeps tight bounds so a runaway request
    # cannot pin a pooled connection; workers get a much larger statement
    # budget because full scans and integrity passes legitimately run long.
    database_statement_timeout_ms: int = Field(default=30000, ge=0, le=86_400_000)
    database_lock_timeout_ms: int = Field(default=5000, ge=0, le=86_400_000)
    database_idle_in_tx_timeout_ms: int = Field(default=60000, ge=0, le=86_400_000)
    # Worker pool: kept separate from the API pool so background jobs can never
    # exhaust the connections serving HTTP requests.
    worker_database_pool_size: int = Field(default=5, ge=1, le=100)
    worker_database_max_overflow: int = Field(default=5, ge=0, le=100)
    worker_database_pool_timeout: int = Field(default=30, ge=0, le=3600)
    worker_database_statement_timeout_ms: int = Field(default=0, ge=0, le=86_400_000)
    worker_database_lock_timeout_ms: int = Field(default=10000, ge=0, le=86_400_000)
    worker_database_idle_in_tx_timeout_ms: int = Field(
        default=300000, ge=0, le=86_400_000
    )
    library_roots: list[str] = Field(default_factory=lambda: ["/library", "/downloads"])
    download_root: str = "/downloads"
    cold_storage_root: str = ""
    archive_roots: list[str] = Field(default_factory=list)
    auto_archive_downloads: bool = False
    archive_delete_source: bool = False
    thumbnail_cache_dir: str = "/gv-cache/thumbs"
    generate_thumbnails: bool = True
    # Worker count for thumbnail generation; 0 would create no workers at all
    # (the seeding loop then waits forever), so it is bounded like the other
    # concurrency knobs.
    thumbnail_workers: int = Field(default=4, ge=1, le=16)
    log_level: str = "INFO"
    log_json: bool = False
    log_file: str | None = None
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 3
    scan_batch_size: int = 500
    auth_secret: str | None = None
    # True when ``auth_secret`` was generated in this process because neither
    # env nor the database provided one; app.auth then restores the persisted
    # secret on first request so every worker signs sessions identically.
    auth_secret_ephemeral: bool = False
    _generated_auth_secret: str | None = PrivateAttr(default=None)
    _dedup_fallback: tuple[str, ...] = PrivateAttr(default=())
    auth_password_hash: str | None = None
    auth_password: str | None = None
    auth_required: bool = True
    auth_cookie_name: str = "galleryvault_session"
    auth_session_ttl: int = 2592000  # 30 days
    auth_cookie_secure: bool = False
    tag_translation_update_interval_minutes: int = 720
    exhentai_base_url: str = "https://exhentai.org"
    exhentai_cookies: dict[str, str] = Field(default_factory=dict)
    http_proxy: str | None = None
    socks5_proxy: str | None = None
    download_quality: str = "resample"
    # Quality tier used by the ExHentai archive download channel: the manual
    # archive dialog default and the scheduled-scan tier (``resample`` keeps GP
    # cost and bandwidth low; ``original`` fetches the full images).
    archive_quality: str = "resample"
    # Scheduled favorites scan: whether large galleries are downloaded through
    # the ExHentai archive (zip) channel instead of page-by-page.
    favorites_archive_enabled: bool = False
    # Scheduled-scan archive threshold: galleries with ``filecount`` strictly
    # greater than this are archived, the rest download page-by-page. 0 = all.
    favorites_archive_max_pages: int = 0
    # When the archive channel cannot serve a gallery (tier unavailable, GP too
    # low, archive corrupt), fall back to page-by-page instead of failing the
    # whole task. Page-by-page costs no GP but uses H@H traffic.
    archive_fallback_pages: bool = True
    # Which title seeds the on-disk download folder name (``<gid>-<title>``).
    # Independent of the display-title setting; ``japanese`` (default) keeps
    # Ehviewer-style naming, ``english`` prefers the romaji/English title.
    download_title: str = "japanese"
    use_hah: bool = True
    download_concurrency: int = 2
    # Pages fetched in parallel per gallery. H@H nodes limit concurrent
    # connections per source IP (roughly 4-6), so defaulting low avoids a
    # connect-error storm on lossy proxy paths; user-tunable via settings.
    page_concurrency: int = 4
    # Watchdogs for slow H@H image nodes: a total wall-clock budget per image,
    # a minimum average throughput enforced after a short warm-up window, and
    # the warm-up itself.  A node that trickles a few KB/s without ever going
    # fully idle would otherwise hold a download worker for many minutes.
    image_download_timeout_seconds: int = 120
    image_slow_warmup_seconds: int = 30
    image_min_speed_kb_s: int = 10
    # Cap on parallel ExHentai requests across ALL background workers (tag
    # sync, downloads, favorites, covers). Kept low to avoid tripping
    # ExHentai's anti-abuse when several tasks run at once.
    exhentai_max_concurrency: int = Field(default=6, ge=1, le=32)
    # Direct-connect reader self-limit. The browser fetches the image bytes from
    # H@H; the server only resolves URLs, but still caps concurrent resolves so
    # one reader cannot monopolise the shared ExHentai page budget.
    online_reader_concurrency: int = Field(default=3, ge=1, le=16)
    # Disk ceiling for the optional server-side online-image cache (proxy mode);
    # kept here so both reader modes share one settings surface.
    online_cache_max_mb: int = Field(default=512, ge=16)
    title_display: str = "japanese"
    auto_sync_tags: bool = True
    tag_sync_interval_seconds: float = 1.5
    tag_sync_concurrency: int = Field(default=4, ge=1, le=32)
    favorites_poll_interval_minutes: int = 720
    trusted_proxies: list[str] = Field(default_factory=list)
    telegram_bot_token: str | None = None
    telegram_chat_ids: list[str] = Field(default_factory=list)
    telegram_allowed_user_ids: list[int] = Field(default_factory=list)
    telegram_notify_level: str = "summary"
    telegram_notify_lang: str = "zh"
    favorites_categories: list[int] = Field(default_factory=lambda: list(range(10)))
    download_favorites_enabled: bool = False
    # Where a favourites row that only exists in the cloud opens: ``app`` keeps
    # the user in the in-app online detail (reading progress + enqueue context
    # stay continuous), ``external`` opens the ExHentai page in a new tab.
    favorites_cloud_open: str = "app"
    duplicate_policy: str = "keep_first"
    # Content-based duplicates (docs/specs/dedup-series.md §7.1).
    dedup_worker_enabled: bool = False
    dedup_engine: str = "title"
    global_paused: bool = False
    model_config = SettingsConfigDict(
        extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

    @field_validator("library_roots", mode="before")
    @classmethod
    def validate_library_roots(cls, value: object) -> list[str]:
        return cls.parse_library_roots(value)

    @field_validator("archive_roots", mode="before")
    @classmethod
    def validate_archive_roots(cls, value: object) -> list[str]:
        return cls.parse_archive_roots(value)

    @field_validator("exhentai_cookies", mode="before")
    @classmethod
    def parse_cookies(cls, value: object) -> dict[str, str]:
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            return {str(k): str(v) for k, v in value.items()}
        parsed = json.loads(str(value))
        if not isinstance(parsed, dict):
            raise TypeError("EXHENTAI_COOKIES must be a JSON object")
        return {str(k): str(v) for k, v in parsed.items()}

    @field_validator("exhentai_base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        from urllib.parse import urlparse

        host = (urlparse(value or "").hostname or "").lower()
        if host not in {"exhentai.org", "e-hentai.org"} and not host.endswith(
            (".exhentai.org", ".e-hentai.org")
        ):
            raise ValueError("exhentai_base_url must be on exhentai.org / e-hentai.org")
        return value

    @field_validator("telegram_chat_ids", "favorites_categories", "trusted_proxies", mode="before")
    @classmethod
    def parse_list(cls, value: object) -> list[object]:
        if isinstance(value, list):
            return value
        if value is None or value == "":
            return []
        try:
            parsed = json.loads(str(value))
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            return [item.strip() for item in str(value).split(",") if item.strip()]

    @model_validator(mode="after")
    def validate_proxy(self) -> "Settings":
        if self.http_proxy and self.socks5_proxy:
            raise ValueError("configure only one proxy")
        if self.download_quality not in {"original", "resample"}:
            raise ValueError("download_quality must be 'original' or 'resample'")
        if self.archive_quality not in {"original", "resample"}:
            raise ValueError("archive_quality must be 'original' or 'resample'")
        if self.favorites_archive_max_pages < 0:
            raise ValueError("favorites_archive_max_pages must be >= 0")
        if self.download_title not in {"japanese", "english"}:
            raise ValueError("download_title must be 'japanese' or 'english'")
        if self.favorites_cloud_open not in {"app", "external"}:
            raise ValueError("favorites_cloud_open must be 'app' or 'external'")
        if self.title_display not in {"japanese", "english", "directory"}:
            raise ValueError("title_display must be 'japanese', 'english', or 'directory'")
        if self.telegram_notify_level not in {"summary", "immediate", "failures_only", "off"}:
            raise ValueError(
                "telegram_notify_level must be 'summary', 'immediate', 'failures_only', or 'off'"
            )
        if self.telegram_notify_lang not in {"zh", "en"}:
            raise ValueError("telegram_notify_lang must be 'zh' or 'en'")
        if self.image_download_timeout_seconds < 1:
            raise ValueError("image_download_timeout_seconds must be >= 1")
        if self.image_slow_warmup_seconds < 1:
            raise ValueError("image_slow_warmup_seconds must be >= 1")
        if self.image_min_speed_kb_s < 1:
            raise ValueError("image_min_speed_kb_s must be >= 1")
        from .services.duplicate_resolver import DUPLICATE_POLICIES

        if self.duplicate_policy not in DUPLICATE_POLICIES:
            raise ValueError(f"duplicate_policy must be one of {', '.join(DUPLICATE_POLICIES)}")
        if self.dedup_engine not in DEDUP_ENGINES:
            raise ValueError(f"dedup_engine must be one of {', '.join(DEDUP_ENGINES)}")
        return self

    @classmethod
    def parse_library_roots(cls, value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        text = str(value).strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except json.JSONDecodeError:
            pass
        # Accept comma separated lists as well as one path per line (textarea).
        return [
            part.strip()
            for line in text.splitlines()
            for part in line.split(",")
            if part.strip()
        ]

    @classmethod
    def parse_archive_roots(cls, value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if value is None:
            return []
        text = str(value).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except json.JSONDecodeError:
            pass
        return [
            part.strip()
            for line in text.splitlines()
            for part in line.split(",")
            if part.strip()
        ]

    @property
    def dedup_fallback(self) -> tuple[str, ...]:
        return self._dedup_fallback

    @property
    def active_dedup_engine(self) -> str:
        return "title" if self._dedup_fallback else self.dedup_engine

    def with_dedup_fallback(self, reasons: tuple[str, ...]) -> "Settings":
        copy = self.model_copy()
        copy._dedup_fallback = reasons
        return copy

    def model_post_init(self, __context: object, /) -> None:
        self.library_roots = self.parse_library_roots(self.library_roots)
        self.archive_roots = self.parse_archive_roots(self.archive_roots)
        if not self.archive_roots and (self.cold_storage_root or "").strip():
            self.archive_roots = [(self.cold_storage_root or "").strip()]
        if self.archive_roots:
            self.cold_storage_root = self.archive_roots[0]
        else:
            self.cold_storage_root = ""
        if not self.auth_secret:
            self.auth_secret = secrets.token_urlsafe(32)
            self.auth_secret_ephemeral = True
            self._generated_auth_secret = self.auth_secret
            logger.info("AUTH_SECRET not set in env, will use DB-persisted secret or generate a new one")


def normalize_library_roots(value: object) -> list[str]:
    roots = Settings.parse_library_roots(value)
    result: list[str] = []
    seen: set[str] = set()
    for root in roots:
        normalized = str(Path(root).expanduser())
        key = str(Path(normalized).resolve(strict=False))
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def normalize_archive_roots(value: object) -> list[str]:
    roots = Settings.parse_archive_roots(value)
    result: list[str] = []
    seen: set[str] = set()
    for root in roots:
        normalized = str(Path(root).expanduser())
        key = str(Path(normalized).resolve(strict=False))
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def library_root_warnings(roots: list[str]) -> list[str]:
    return [
        f"Library root is missing or unreadable: {root}"
        for root in roots
        if not Path(root).exists() or not os.access(root, os.R_OK)
    ]


COLD_ARCHIVE_MAX_CBZ_BYTES: int = 2 * 1024 * 1024 * 1024  # 2GiB


EDITABLE_SETTINGS = {
    "library_roots",
    "cold_storage_root",
    "archive_roots",
    "auto_archive_downloads",
    "archive_delete_source",
    "exhentai_base_url",
    "exhentai_cookies",
    "http_proxy",
    "socks5_proxy",
        "download_root",
        "download_concurrency",
        "page_concurrency",
        "download_quality",
        "download_title",
        "archive_quality",
        "favorites_archive_enabled",
        "favorites_archive_max_pages",
        "archive_fallback_pages",
        "use_hah",
        "image_download_timeout_seconds",
        "image_slow_warmup_seconds",
        "image_min_speed_kb_s",
        "title_display",
        "auto_sync_tags",
        "tag_sync_interval_seconds",
        "tag_sync_concurrency",
        "favorites_poll_interval_minutes",
    "favorites_categories",
    "download_favorites_enabled",
    "favorites_cloud_open",
    "telegram_bot_token",
    "telegram_chat_ids",
    "telegram_allowed_user_ids",
    "telegram_notify_level",
    "telegram_notify_lang",
    "auth_required",
    "tag_translation_update_interval_minutes",
    "generate_thumbnails",
    "thumbnail_workers",
    "duplicate_policy",
    "dedup_worker_enabled",
    "dedup_engine",
    "trusted_proxies",
    "global_paused",
    "online_reader_concurrency",
    "online_cache_max_mb",
}


@functools.lru_cache(maxsize=1)
def load_settings() -> Settings:
    """Load Settings from environment variables + built-in defaults.

    There is no config.json and no secrets file: everything user-editable is
    persisted in PostgreSQL (``app_config.user_settings``) and re-applied at
    startup.  Only infrastructure values that are needed to reach the database
    (``database_url``, the pool/timeout tuning knobs, ``log_level``,
    ``log_json``, ``scan_batch_size``) come from the environment, and they all
    have sensible defaults.

    The result is cached for the process lifetime.  This is the environment
    baseline only: runtime settings are read from ``app_state.settings``
    (which may be a ``model_copy`` with database values applied).  Tests that
    mutate the environment must clear the cache via
    ``load_settings.cache_clear()`` (``tests/conftest.py`` does this around
    every test).
    """
    return Settings()


def get_settings() -> Settings:
    return load_settings()
