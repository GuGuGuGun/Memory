"""Thin MCP wrapper for get_dependency."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from memory.core.memory_manager import MemoryManager
from memory.models.schemas import (
    ErrorResponse,
    GetDependencyRequest,
    GetDependencyResponse,
)

from ._common import format_backend_error, validate_request


def get_dependency(
    memory_manager: MemoryManager, payload: Mapping[str, Any]
) -> GetDependencyResponse | ErrorResponse:
    """Validate input, delegate to MemoryManager, then format the response."""

    request = validate_request(GetDependencyRequest, payload)
    if isinstance(request, ErrorResponse):
        return request

    try:
        dependency_graph = memory_manager.get_dependency(
            request.target_name,
            degree=request.degree,
        )
        if dependency_graph is None:
            return ErrorResponse(
                code="target_not_found",
                message="未找到目标依赖图",
                target=request.target_name,
                details=None,
                retryable=False,
            )

        # Why: 依赖图输出契约比底层图模型更稳定，这里统一经由 schema 工厂收口，避免 wrapper 自己拼字段。
        return GetDependencyResponse.from_dependency_graph(dependency_graph)
    except Exception as exc:
        return format_backend_error(exc, target=request.target_name)
