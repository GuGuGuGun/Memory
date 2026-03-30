"""Phase 6 server composition for the Memory MCP service.

Why: server 层只负责装配配置、存储、核心编排与 MCP 暴露边界，
避免把 Tool 逻辑或存储细节重新塞回入口文件，保持 Phase 6 集成仍然是薄装配层。
"""

from __future__ import annotations

import logging
from fnmatch import fnmatch
from dataclasses import dataclass
import importlib
from pathlib import Path
import shutil
from typing import Any

import structlog
from pydantic import BaseModel

from .config import MemorySettings, get_settings, resolve_project_root
from .core.graph_memory import GraphMemory
from .core.memory_manager import MemoryManager
from .core.tree_memory import TreeMemory
from .models.sync import FileChange, FileChangeType
from .skills import (
    fetch_source as fetch_source_skill,
    get_dependency as get_dependency_skill,
    get_skeleton as get_skeleton_skill,
    search_index as search_index_skill,
)
from .storage import GraphStore, TreeStore, VectorStore, ensure_storage_layout
from .sync import EmbeddingSystem, IncrementalASTParser


FULL_INDEX_IGNORE_PATTERNS = [
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "*.pyc",
]


class ServerDependencyError(RuntimeError):
    """Raised when the runtime MCP server dependency is unavailable."""


@dataclass(frozen=True)
class MemoryServerRuntime:
    """Composed runtime state shared by bootstrap and MCP server startup."""

    settings: MemorySettings
    logger: structlog.stdlib.BoundLogger
    project_root: Path
    layout: Any
    tree_store: TreeStore
    graph_store: GraphStore
    vector_store: VectorStore
    memory_manager: MemoryManager
    index_startup_mode: str
    index_startup_reason: str

    @property
    def bootstrap_payload(self) -> dict[str, Any]:
        return {
            "event": "server_bootstrap",
            "phase": "startup",
            "status": "completed",
            "server_mode": self.settings.server_mode,
            "data_dir": str(self.settings.data_dir),
            "project_root": str(self.project_root),
            "project_key": self.layout.project_key,
            "project_data_dir": str(self.layout.project_dir),
            "tree_path": str(self.layout.tree_path),
            "graph_path": str(self.layout.graph_path),
            "chroma_dir": str(self.layout.chroma_dir),
            "index_startup_mode": self.index_startup_mode,
            "index_startup_reason": self.index_startup_reason,
            "version": self.settings.app_version,
        }


def _load_fastmcp() -> type[Any] | None:
    """Load FastMCP lazily so the repo remains testable without the SDK installed."""

    try:
        module = importlib.import_module("mcp.server.fastmcp")
    except ModuleNotFoundError as exc:  # pragma: no cover - dependency-missing path
        if exc.name in {"mcp", "mcp.server", "mcp.server.fastmcp"}:
            return None
        raise

    fastmcp = getattr(module, "FastMCP", None)
    if isinstance(fastmcp, type):
        return fastmcp
    return None


def configure_logging(log_level: str) -> structlog.stdlib.BoundLogger:
    """Configure structured logging for bootstrap and runtime boundaries."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.add_log_level,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    return structlog.get_logger("memory.server")


def build_runtime(settings: MemorySettings | None = None) -> MemoryServerRuntime:
    """Assemble the storage and core runtime used by the MCP server."""

    resolved_settings = settings or get_settings()
    logger = configure_logging(resolved_settings.log_level)
    try:
        project_root = resolve_project_root(resolved_settings)
        layout = ensure_storage_layout(resolved_settings, logger=logger)

        tree_store = TreeStore(layout.tree_path, logger=logger)
        graph_store = GraphStore(layout.graph_path, logger=logger)
        vector_store = VectorStore(layout.chroma_dir, logger=logger)

        tree_memory = TreeMemory(
            tree_store,
            vector_store=vector_store,
            project_root=project_root,
            logger=logger,
        )
        graph_memory = GraphMemory(graph_store, logger=logger)
        memory_manager = MemoryManager(
            tree_memory=tree_memory,
            graph_memory=graph_memory,
            parser=IncrementalASTParser(project_root=project_root, logger=logger),
            embedding_system=EmbeddingSystem(vector_store=vector_store, logger=logger),
            logger=logger,
        )
        index_startup_mode, index_startup_reason = _decide_index_startup_mode(
            layout=layout,
            tree_store=tree_store,
            graph_store=graph_store,
        )
    except Exception as exc:
        logger.error(
            "mcp_server_runtime_build_failed",
            target="memory.server",
            phase="startup",
            status="failed",
            retryable=False,
            error_code="configuration_error",
            details={"reason": str(exc)},
        )
        raise

    return MemoryServerRuntime(
        settings=resolved_settings,
        logger=logger,
        project_root=project_root,
        layout=layout,
        tree_store=tree_store,
        graph_store=graph_store,
        vector_store=vector_store,
        memory_manager=memory_manager,
        index_startup_mode=index_startup_mode,
        index_startup_reason=index_startup_reason,
    )


def _decide_index_startup_mode(
    *,
    layout,
    tree_store: TreeStore,
    graph_store: GraphStore,
) -> tuple[str, str]:
    """Decide whether startup needs a first full index or can reuse cached artifacts.

    Why: 这里的判定只覆盖当前仓库已持久化的结构化产物（tree/graph），用于区分
    “首次启动需重建结构索引”与“可复用本地结构快照继续启动”，不是完整的索引健康检查。
    """

    if not layout.tree_path.exists():
        return "full_index_required", "tree_snapshot_missing"
    if not layout.graph_path.exists():
        return "full_index_required", "graph_snapshot_missing"

    tree_nodes = tree_store.list_nodes()
    if not tree_nodes:
        return "full_index_required", "tree_snapshot_unusable"

    graph_nodes, _ = graph_store.load_snapshot()
    if not graph_nodes:
        return "full_index_required", "graph_snapshot_unusable"

    if not _has_vector_cache_artifacts(layout.chroma_dir):
        return "full_index_required", "vector_index_missing"

    return "reuse_cached_index", "persisted_artifacts_available"


def _has_vector_cache_artifacts(chroma_dir: Path) -> bool:
    """Return whether the persisted vector cache contains reusable Chroma artifacts.

    Why: Chroma Cookbook 的 Storage Layout 文档说明 PersistentClient 会在持久化目录下
    生成 `chroma.sqlite3`，并在真正写入集合数据后创建 UUID 命名的 collection 子目录，
    其中包含 `index_metadata.pickle`、`header.bin` 等索引文件。这里据此做最小可复用判定，
    避免把空目录、垃圾文件或无关残留误判为可复用缓存。
    """

    if not chroma_dir.exists():
        return False

    sqlite_path = chroma_dir / "chroma.sqlite3"
    if not sqlite_path.is_file():
        return False

    required_collection_artifacts = {
        "index_metadata.pickle",
        "header.bin",
    }
    try:
        for child in chroma_dir.iterdir():
            if not child.is_dir():
                continue
            artifact_names = {item.name for item in child.iterdir() if item.is_file()}
            if required_collection_artifacts.issubset(artifact_names):
                return True
    except OSError:
        return False
    return False


def _ensure_startup_index(runtime: MemoryServerRuntime) -> None:
    """Run the first full index only when startup artifacts are missing or unusable."""

    if runtime.index_startup_mode != "full_index_required":
        return

    _run_initial_full_index(runtime)


def _run_initial_full_index(runtime: MemoryServerRuntime) -> None:
    """Build initial tree/graph/vector artifacts from project Python files.

    Why: 首次启动需要的是一次显式的 bootstrap rebuild，而不是把 Phase 5 的增量监听
    生命周期混进 server 入口；这里仅复用既有 parser -> tree/graph/vector 写入链路。
    """

    runtime.logger.info(
        "initial_full_index",
        target=str(runtime.project_root),
        phase="startup",
        status="started",
        retryable=True,
        index_startup_reason=runtime.index_startup_reason,
    )

    changed_files = [
        FileChange(path=path, change_type=FileChangeType.CREATED)
        for path in _collect_indexable_python_files(runtime.project_root)
    ]

    try:
        _reset_runtime_storage(runtime)
        runtime.memory_manager.update_from_diff(changed_files)
    except Exception as exc:
        runtime.logger.error(
            "initial_full_index",
            target=str(runtime.project_root),
            phase="startup",
            status="failed",
            retryable=False,
            changed_files_count=len(changed_files),
            error_code="storage_unavailable",
            details=str(exc),
        )
        raise

    runtime.logger.info(
        "initial_full_index",
        target=str(runtime.project_root),
        phase="startup",
        status="completed",
        changed_files_count=len(changed_files),
        index_startup_reason=runtime.index_startup_reason,
    )


def _collect_indexable_python_files(project_root: Path) -> list[str]:
    """Return project-relative Python source paths for initial bootstrap indexing."""

    project_root = project_root.resolve()
    file_paths: list[str] = []
    for candidate in sorted(project_root.rglob("*.py")):
        relative_path = candidate.relative_to(project_root)
        if _should_ignore_full_index_path(relative_path):
            continue
        file_paths.append(relative_path.as_posix())
    return file_paths


def _should_ignore_full_index_path(relative_path: Path) -> bool:
    for part in relative_path.parts:
        if part.startswith("."):
            return True
        if any(fnmatch(part, pattern) for pattern in FULL_INDEX_IGNORE_PATTERNS):
            return True

    return fnmatch(relative_path.name, "*.pyc")


def _reset_runtime_storage(runtime: MemoryServerRuntime) -> None:
    """Clear persisted artifacts before an explicit full-index rebuild."""

    for snapshot_path in (runtime.layout.tree_path, runtime.layout.graph_path):
        if snapshot_path.exists():
            snapshot_path.unlink()

    if runtime.layout.chroma_dir.exists():
        shutil.rmtree(runtime.layout.chroma_dir)

    runtime.tree_store._snapshot_corrupted = False
    runtime.tree_store._cached_nodes = None
    runtime.graph_store._snapshot_corrupted = False
    runtime.graph_store._cached_nodes = None
    runtime.graph_store._cached_edges = None
    runtime.vector_store._collection = None


def bootstrap_server(settings: MemorySettings | None = None) -> dict[str, Any]:
    """Run startup assembly and return bootstrap metadata."""

    runtime = build_runtime(settings)
    payload = runtime.bootstrap_payload
    runtime.logger.info(
        payload["event"],
        phase=payload["phase"],
        status=payload["status"],
        server_mode=payload["server_mode"],
        data_dir=payload["data_dir"],
        project_root=payload["project_root"],
        project_key=payload["project_key"],
        index_startup_mode=payload["index_startup_mode"],
        index_startup_reason=payload["index_startup_reason"],
        version=payload["version"],
    )
    return payload


def create_mcp_server(
    settings: MemorySettings | None = None,
    *,
    server_cls=None,
):
    """Create and register the Phase 6 MCP server instance."""

    runtime = build_runtime(settings)
    _ensure_startup_index(runtime)
    resolved_server_cls = server_cls or _load_fastmcp()
    if resolved_server_cls is None:
        runtime.logger.error(
            "mcp_server_dependency_missing",
            target="memory.server",
            phase="startup",
            status="failed",
            retryable=False,
            error_code="configuration_error",
            details="Install the 'mcp' package to enable stdio MCP server startup.",
        )
        raise ServerDependencyError(
            "MCP Python SDK is not installed. Install the 'mcp' package first."
        )

    app = resolved_server_cls("Memory")
    _register_tools(app, runtime.memory_manager)
    runtime.logger.info(
        "mcp_server_tools_registered",
        target="memory.server",
        phase="startup",
        status="completed",
        results_count=4,
        index_startup_mode=runtime.index_startup_mode,
        index_startup_reason=runtime.index_startup_reason,
        details={"tool_names": TOOL_NAMES},
    )
    return app


TOOL_NAMES = [
    "search_index",
    "get_skeleton",
    "get_dependency",
    "fetch_source",
]


def _register_tools(app, memory_manager: MemoryManager) -> None:
    """Register the documented tool surface on the MCP server."""

    @app.tool()
    def search_index(query: str) -> Any:
        """Search indexed module summaries by semantic query."""

        return _normalize_tool_response(
            search_index_skill(memory_manager, {"query": query})
        )

    @app.tool()
    def get_skeleton(file_paths: list[str]) -> Any:
        """Return file skeletons for one or more project-relative paths."""

        return _normalize_tool_response(
            get_skeleton_skill(memory_manager, {"file_paths": file_paths})
        )

    @app.tool()
    def get_dependency(target_name: str, degree: int = 1) -> Any:
        """Return caller and callee relationships for a symbol."""

        return _normalize_tool_response(
            get_dependency_skill(
                memory_manager,
                {"target_name": target_name, "degree": degree},
            )
        )

    @app.tool()
    def fetch_source(
        file_path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str | dict[str, Any]:
        """Read project source by file path and optional inclusive line range."""

        return _normalize_tool_response(
            fetch_source_skill(
                memory_manager,
                {
                    "file_path": file_path,
                    "start_line": start_line,
                    "end_line": end_line,
                },
            )
        )


def _normalize_tool_response(response: str | BaseModel) -> str | dict[str, Any]:
    """Convert Pydantic tool payloads into plain Python objects for MCP transport."""

    if isinstance(response, BaseModel):
        return response.model_dump(mode="json")
    return response


def main() -> int:
    """CLI entrypoint for ``python -m memory.server``."""

    app = create_mcp_server()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
