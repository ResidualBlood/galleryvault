from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Gallery
from .base import BaseRepository
from .galleries_common import (  # noqa: F401
    _IMAGE_MAGIC_PREFIXES,
    _TITLE_SORT_COL_CACHE,
    _dialect_insert,
    _is_valid_page_header,
    _session_dialect,
    _title_sort_column,
    _upsert_uploader_tag,
)
from .galleries_ingest import GalleryIngestMixin
from .galleries_metadata import GalleryMetadataMixin
from .galleries_progress import GalleryProgressMixin
from .galleries_query import GalleryQueryMixin


class GalleryRepository(
    GalleryQueryMixin,
    GalleryMetadataMixin,
    GalleryIngestMixin,
    GalleryProgressMixin,
    BaseRepository[Gallery],
):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Gallery)
