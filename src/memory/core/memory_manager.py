"""Core memory manager coordinating tree and graph wrappers."""

from __future__ import annotations

import structlog

from memory.models.sync import FileChange


class MemoryManager:
    """Synchronously delegate Phase 3 query/update flows to core memories.

    Why: manager 层只负责固定跨模块调用顺序，尤其是先完成 TreeMemory 写入，
    再允许 GraphMemory 继续更新，避免局部失败时产生双轨状态漂移。
    """

    def __init__(
        self,
        tree_memory,
        graph_memory,
        parser=None,
        embedding_system=None,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.tree_memory = tree_memory
        self.graph_memory = graph_memory
        self.parser = parser
        self.embedding_system = embedding_system
        self.logger = logger or structlog.get_logger("memory.core.manager")

    def search_index(self, query: str):
        return self.tree_memory.search_index(query)

    def get_skeleton(self, file_paths: list[str]):
        return self.tree_memory.get_skeleton(file_paths)

    def get_dependency(self, target_name: str, degree: int = 1):
        return self.graph_memory.get_dependency(target_name, degree=degree)

    def fetch_source(
        self,
        file_path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ):
        return self.tree_memory.fetch_source(
            file_path,
            start_line=start_line,
            end_line=end_line,
        )

    def update_from_diff(self, changed_files: list[FileChange]) -> None:
        if not changed_files:
            return

        if self.parser is None:
            self.tree_memory.update_from_diff(changed_files)
            self.graph_memory.update_from_diff(changed_files)
            return

        parse_result = self.parser.parse_changes(changed_files)
        if parse_result.failures:
            self.logger.warning(
                "memory_manager_parse_changes",
                target="memory_manager",
                phase="parse",
                status="degraded",
                retryable=True,
                changed_files_count=len(changed_files),
                error_code="parse_failed",
                details={
                    "failed_paths": [failure.path for failure in parse_result.failures],
                    "failure_count": len(parse_result.failures),
                },
            )

        apply_tree_parse_result = getattr(self.tree_memory, "apply_parse_result", None)
        apply_graph_parse_result = getattr(
            self.graph_memory, "apply_parse_result", None
        )

        if apply_tree_parse_result is None or apply_graph_parse_result is None:
            self.tree_memory.update_from_diff(changed_files)
            self.graph_memory.update_from_diff(changed_files)
            return

        apply_tree_parse_result(parse_result)
        apply_graph_parse_result(parse_result)

        if self.embedding_system is not None:
            self.embedding_system.apply_parse_result(parse_result)
