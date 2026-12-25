from __future__ import annotations

from .eh import parsers as _parsers
from .eh.parsers.archive import *
from .eh.parsers.errors import *
from .eh.parsers.favorites import *
from .eh.parsers.gallery import *
from .eh.parsers.search import *
from .eh.parsers.showpage import *

__all__ = _parsers.__all__
