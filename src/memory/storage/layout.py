"""Project-scoped storage layout helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import structlog

from memory.config import MemorySettings, build_project_key, resolve_project_root


@dataclass(frozen=True)
class StorageLayout:
    project_root: Path
    project_key: str
    project_dir: Path
    tree_path: Path
    graph_path: Path
    chroma_dir: Path


def build_storage_layout(settings: MemorySettings) -> StorageLayout:
    """Build deterministic storage paths for the current project."""

    project_root = resolve_project_root(settings)
    project_key = build_project_key(project_root)
    project_dir = settings.data_dir / project_key
    return StorageLayout(
        project_root=project_root,
        project_key=project_key,
        project_dir=project_dir,
        tree_path=project_dir / "tree.json",
        graph_path=project_dir / "graph.json",
        chroma_dir=project_dir / "chroma",
    )


def ensure_storage_layout(
    settings: MemorySettings, logger: structlog.stdlib.BoundLogger | None = None
) -> StorageLayout:
    """Create the project-scoped storage directories if missing.

    Why: Phase 2 的最小交付是让每个项目拥有独立持久化目录，初始化逻辑集中在
    一个地方后，后续 server/core 接入时不会重复创建或遗漏目录。
    """

    layout = build_storage_layout(settings)
    layout.project_dir.mkdir(parents=True, exist_ok=True)
    layout.chroma_dir.mkdir(parents=True, exist_ok=True)
    if logger is not None:
        logger.info(
            "storage_layout_ready",
            target=str(layout.project_root),
            phase="startup",
            status="completed",
            project_key=layout.project_key,
        )
    return layout
