"""Graph memory orchestration wrapper."""

from __future__ import annotations

from typing import TYPE_CHECKING
from time import perf_counter

import structlog

from memory.models.graph import DependencyGraph
from memory.models.sync import ParseResult

if TYPE_CHECKING:
    from memory.models.sync import FileChange
    from memory.storage.graph_store import GraphStore


class GraphMemory:
    """Synchronous core wrapper around ``GraphStore`` queries.

    Why: Phase 3 先把核心层边界固定为同步包装器，复用既有存储契约，
    避免在 parser / watcher 尚未落地时把未来增量刷新实现错误地下沉到 core。
    """

    def __init__(
        self,
        graph_store: GraphStore,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.graph_store = graph_store
        self.logger = logger or structlog.get_logger("memory.core.graph")
        self._dependency_cache: dict[tuple[str, int], DependencyGraph | None] = {}

    def get_dependency(
        self, target_name: str, degree: int = 1
    ) -> DependencyGraph | None:
        """Return the dependency graph for a target name via the store."""
        cache_key = (target_name, degree)
        if cache_key in self._dependency_cache:
            cached = self._dependency_cache[cache_key]
            self.logger.debug(
                "graph_memory_get_dependency",
                target=target_name,
                phase="query",
                status="completed",
                duration_ms=0.0,
                details={"cache_hit": True, "degree": degree},
            )
            return cached

        started_at = perf_counter()
        try:
            result = self.graph_store.query_dependencies(
                target_name=target_name, degree=degree
            )
        except Exception as exc:
            self.logger.warning(
                "graph_memory_get_dependency",
                target=target_name,
                phase="query",
                status="degraded",
                duration_ms=(perf_counter() - started_at) * 1000,
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return None
        self._dependency_cache[cache_key] = result
        self.logger.debug(
            "graph_memory_get_dependency",
            target=target_name,
            phase="query",
            status="completed",
            duration_ms=(perf_counter() - started_at) * 1000,
            details={"cache_hit": False, "degree": degree, "has_result": result is not None},
        )
        return result

    def update_from_diff(self, changed_files: list[FileChange]) -> None:
        """Keep the Phase 3 incremental-update boundary without parser-side writes.

        Why: 当前仓库只冻结 core 层会接收变更批次这一事实，真正把文件差异解析为
        graph nodes / edges 的逻辑仍属于后续 parser 与 sync 阶段，因此这里显式降级为
        不写入存储，避免伪造未定义的图更新算法。
        """

        if not changed_files:
            return

        self._clear_query_cache()

        self.logger.warning(
            "graph_memory_update_deferred",
            target="graph_memory",
            phase="respond",
            status="degraded",
            retryable=True,
            changed_files_count=len(changed_files),
            details="incremental graph refresh is deferred until parser outputs are available",
        )

    def apply_parse_result(self, parse_result: ParseResult) -> None:
        """Replace graph artifacts for touched modules from parser output."""

        self._clear_query_cache()

        delete_modules = getattr(self.graph_store, "delete_modules", None)
        if parse_result.deleted_paths and delete_modules is not None:
            delete_modules(parse_result.deleted_paths)

        if not parse_result.graph_nodes and not parse_result.graph_edges:
            return

        modules = {
            node.module
            for node in parse_result.graph_nodes
            if isinstance(node.module, str)
        }
        if not modules:
            return

        replace_for_modules = getattr(self.graph_store, "replace_for_modules", None)
        if replace_for_modules is not None:
            replace_for_modules(
                modules, parse_result.graph_nodes, parse_result.graph_edges
            )
            return

        self.logger.warning(
            "graph_memory_apply_parse_result",
            target=",".join(sorted(modules)),
            phase="persist",
            status="degraded",
            retryable=True,
            error_code="storage_unavailable",
            details="graph store does not expose replace_for_modules()",
        )

    def _clear_query_cache(self) -> None:
        """Clear cached dependency traversals after graph mutations.

        Why: 依赖查询结果直接受增量图更新影响，缓存必须在 parser 写回前后显式失效，
        才不会把旧调用关系继续返回给上层 Skill。
        """

        self._dependency_cache.clear()
