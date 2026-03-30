"""Phase 4 MCP skill wrappers over the core memory manager."""

from __future__ import annotations

from .fetch_source import fetch_source
from .get_dependency import get_dependency
from .get_skeleton import get_skeleton
from .search_index import search_index

__all__ = [
    "fetch_source",
    "get_dependency",
    "get_skeleton",
    "search_index",
]
