"""Thin MCP wrapper for get_skeleton."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from memory.core.memory_manager import MemoryManager
from memory.models.schemas import ErrorResponse, GetSkeletonRequest, GetSkeletonResponse

from ._common import format_backend_error, validate_request


def get_skeleton(
    memory_manager: MemoryManager, payload: Mapping[str, Any]
) -> GetSkeletonResponse | ErrorResponse:
    """Validate input, delegate to MemoryManager, then format the response."""

    request = validate_request(GetSkeletonRequest, payload)
    if isinstance(request, ErrorResponse):
        return request

    try:
        return GetSkeletonResponse(
            skeletons=memory_manager.get_skeleton(request.file_paths)
        )
    except Exception as exc:
        target = request.file_paths[0] if request.file_paths else None
        return format_backend_error(exc, target=target)
