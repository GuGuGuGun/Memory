"""Thin MCP wrapper for search_index."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from memory.core.memory_manager import MemoryManager
from memory.models.schemas import ErrorResponse, SearchIndexRequest, SearchIndexResponse

from ._common import format_backend_error, validate_request


def search_index(
    memory_manager: MemoryManager, payload: Mapping[str, Any]
) -> SearchIndexResponse | ErrorResponse:
    """Validate input, delegate to MemoryManager, then format the response."""

    request = validate_request(SearchIndexRequest, payload)
    if isinstance(request, ErrorResponse):
        return request

    try:
        return SearchIndexResponse(results=memory_manager.search_index(request.query))
    except Exception as exc:
        return format_backend_error(exc, target=request.query)
