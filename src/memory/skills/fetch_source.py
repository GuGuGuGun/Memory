"""Thin MCP wrapper for fetch_source."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from memory.core.memory_manager import MemoryManager
from memory.models.schemas import ErrorResponse, FetchSourceRequest, FetchSourceResponse

from ._common import format_backend_error, validate_request


def fetch_source(
    memory_manager: MemoryManager, payload: Mapping[str, Any]
) -> str | ErrorResponse:
    """Validate input, delegate to MemoryManager, then keep the output as plain text."""

    request = validate_request(FetchSourceRequest, payload)
    if isinstance(request, ErrorResponse):
        return request

    try:
        source = memory_manager.fetch_source(
            request.file_path,
            start_line=request.start_line,
            end_line=request.end_line,
        )
        return FetchSourceResponse(source).root
    except Exception as exc:
        return format_backend_error(exc, target=request.file_path)
