"""Typed runtime configuration for the Memory server."""

from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MemorySettings(BaseSettings):
    """Memory server settings.

    Why: 先把配置边界在入口层收敛，后续 storage/core 接入时可以直接复用，
    避免把环境变量解析散落到不同模块里。
    """

    app_name: str = "memory"
    app_version: str = "0.7.1"
    server_mode: Literal["stdio"] = "stdio"
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    data_dir: Path = Field(default_factory=lambda: Path.home() / ".memory")
    project_root: Path | None = None

    model_config = SettingsConfigDict(
        env_prefix="MEMORY_",
        extra="ignore",
        env_file=".env",
    )


@lru_cache(maxsize=1)
def get_settings() -> MemorySettings:
    """Return cached settings for the current process."""
    return MemorySettings()


def resolve_project_root(settings: MemorySettings) -> Path:
    """Resolve the project root used for project-scoped storage.

    Why: Phase 2 需要把持久化数据隔离到项目级目录下，根路径解析统一放在这里，
    避免 storage 层和入口层各自拼接导致项目哈希不一致。
    """

    return (settings.project_root or Path.cwd()).resolve()


def build_project_key(project_root: Path) -> str:
    """Build a stable project key from the normalized project path."""

    normalized = project_root.as_posix().lower()
    return sha256(normalized.encode("utf-8")).hexdigest()[:16]
