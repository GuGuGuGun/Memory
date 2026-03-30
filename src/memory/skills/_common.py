"""Shared helpers for thin MCP skill wrappers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from memory.models.schemas import ErrorResponse

RequestModelT = TypeVar("RequestModelT", bound=BaseModel)


def validate_request(
    request_model: type[RequestModelT], payload: Mapping[str, Any]
) -> RequestModelT | ErrorResponse:
    """Validate raw request payloads with shared MCP schemas."""

    try:
        return request_model.model_validate(dict(payload))
    except ValidationError as exc:
        return ErrorResponse(
            code="invalid_request",
            message="请求参数无效",
            target=extract_target(payload),
            details={"errors": exc.errors(include_url=False)},
            retryable=False,
        )


def format_backend_error(
    exc: Exception,
    *,
    target: str | None,
) -> ErrorResponse:
    """Normalize backend failures into stable tool-facing payloads."""

    if isinstance(exc, ValueError) and not isinstance(exc, ValidationError):
        return ErrorResponse(
            code="invalid_request",
            message="请求参数无效",
            target=target,
            details={"reason": str(exc)},
            retryable=False,
        )

    return ErrorResponse(
        code="internal_error",
        message="后端处理失败",
        target=target,
        # Why: skill 层只暴露稳定、可测试的摘要字段，避免把 traceback 这类不稳定细节泄露给调用方。
        details={"reason": str(exc)},
        retryable=True,
    )


def extract_target(payload: Mapping[str, Any]) -> str | None:
    """Best-effort extraction of the request target field."""

    for key in ("target_name", "file_path", "query"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value

    file_paths = payload.get("file_paths")
    if isinstance(file_paths, list) and file_paths:
        first_item = file_paths[0]
        if isinstance(first_item, str) and first_item:
            return first_item

    return None
