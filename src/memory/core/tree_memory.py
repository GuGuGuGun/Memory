"""Tree memory core wrapper for synchronous query flows."""

from __future__ import annotations

import hashlib
from pathlib import Path
from time import perf_counter

import structlog

from memory.models.schemas import SearchIndexResult
from memory.models.sync import FileChange, FileChangeType, ParseResult
from memory.models.tree import FileSkeleton, TreeNode


class TreeMemory:
    """Coordinate tree and vector-backed tree memory reads.

    Why: Phase 3 的核心层只负责“查询编排 + 最小增量写入决策”，不重复承载
    存储层持久化细节，也不在解析器尚未落地前伪造 AST/Watcher 能力。
    """

    def __init__(
        self,
        tree_store,
        vector_store=None,
        project_root: Path | str | None = None,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.tree_store = tree_store
        self.vector_store = vector_store
        self.project_root = Path(project_root or ".")
        self.logger = logger or structlog.get_logger("memory.core.tree")
        self._search_cache: dict[tuple[str, int], list[SearchIndexResult]] = {}
        self._skeleton_cache: dict[tuple[str, ...], dict[str, FileSkeleton]] = {}

    def search_index(self, query: str, limit: int = 5) -> list[SearchIndexResult]:
        """Search module summaries from the vector index with graceful fallback."""
        cache_key = (query, limit)
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            self.logger.debug(
                "tree_memory_search_index",
                target=query,
                phase="query",
                status="completed",
                duration_ms=0.0,
                details={"cache_hit": True, "results_count": len(cached)},
            )
            return list(cached)

        started_at = perf_counter()
        if self.vector_store is None:
            self.logger.warning(
                "tree_memory_search_index",
                target=query,
                phase="query",
                status="degraded",
                duration_ms=(perf_counter() - started_at) * 1000,
                retryable=True,
                error_code="storage_unavailable",
                details="vector store is not configured",
            )
            return []

        try:
            hits = self.vector_store.query(query, limit=limit)
        except Exception as exc:
            self.logger.warning(
                "tree_memory_search_index",
                target=query,
                phase="query",
                status="degraded",
                duration_ms=(perf_counter() - started_at) * 1000,
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return []

        if not hits:
            self.logger.debug(
                "tree_memory_search_index",
                target=query,
                phase="query",
                status="completed",
                duration_ms=(perf_counter() - started_at) * 1000,
                details={"cache_hit": False, "results_count": 0},
            )
            return []

        results: list[SearchIndexResult] = []
        for hit in hits:
            node = self._resolve_node_from_hit(hit.id, hit.metadata)
            module_path = self._coalesce_text(
                hit.metadata.get("module_path"),
                node.path if node is not None else None,
            )
            module_name = self._coalesce_text(
                hit.metadata.get("module_name"),
                node.name if node is not None else None,
                Path(module_path).name if module_path else None,
            )
            summary = self._coalesce_text(
                node.summary if node is not None else None,
                hit.document,
            )
            if not module_path or not module_name or not summary:
                continue

            key_files = hit.metadata.get("key_files")
            if not isinstance(key_files, list):
                key_files = self._extract_key_files(node)

            results.append(
                SearchIndexResult(
                    module_path=module_path,
                    module_name=module_name,
                    summary=summary,
                    relevance_score=self._to_relevance_score(hit.distance),
                    key_files=[str(item) for item in key_files],
                )
            )
        self._search_cache[cache_key] = list(results)
        self.logger.debug(
            "tree_memory_search_index",
            target=query,
            phase="query",
            status="completed",
            duration_ms=(perf_counter() - started_at) * 1000,
            details={"cache_hit": False, "results_count": len(results)},
        )
        return results

    def _resolve_node_from_hit(
        self, hit_id: str, metadata: dict[str, object]
    ) -> TreeNode | None:
        node = self._safe_get_node(hit_id)
        if node is not None:
            return node

        file_path = metadata.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            return None
        return self._safe_get_node(self._file_node_id(file_path))

    def get_skeleton(self, file_paths: list[str]) -> dict[str, FileSkeleton]:
        """Return available file skeletons keyed by file path."""
        cache_key = tuple(file_paths)
        cached = self._skeleton_cache.get(cache_key)
        if cached is not None:
            self.logger.debug(
                "tree_memory_get_skeleton",
                target=",".join(file_paths),
                phase="query",
                status="completed",
                duration_ms=0.0,
                details={"cache_hit": True, "results_count": len(cached)},
            )
            return dict(cached)

        started_at = perf_counter()
        try:
            nodes = self.tree_store.list_nodes()
        except Exception as exc:
            self.logger.warning(
                "tree_memory_get_skeleton",
                target=",".join(file_paths),
                phase="query",
                status="degraded",
                duration_ms=(perf_counter() - started_at) * 1000,
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return {}

        skeletons_by_path: dict[str, FileSkeleton] = {}
        for node in nodes:
            if node.path not in file_paths:
                continue
            if isinstance(node.skeleton, FileSkeleton):
                skeletons_by_path[node.path] = node.skeleton
        self._skeleton_cache[cache_key] = dict(skeletons_by_path)
        self.logger.debug(
            "tree_memory_get_skeleton",
            target=",".join(file_paths),
            phase="query",
            status="completed",
            duration_ms=(perf_counter() - started_at) * 1000,
            details={"cache_hit": False, "results_count": len(skeletons_by_path)},
        )
        return skeletons_by_path

    def fetch_source(
        self,
        file_path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """Read source from project_root with inclusive line ranges."""
        resolved_path = self._resolve_project_path(file_path)
        try:
            lines = resolved_path.read_text(encoding="utf-8").splitlines(keepends=True)
        except OSError as exc:
            self.logger.warning(
                "tree_memory_fetch_source",
                target=file_path,
                phase="query",
                status="degraded",
                retryable=True,
                error_code="target_not_found",
                details=str(exc),
            )
            return ""

        start_index = 0 if start_line is None else max(start_line - 1, 0)
        end_index = len(lines) if end_line is None else max(end_line, 0)
        return "".join(lines[start_index:end_index])

    def update_from_diff(self, changed_files: list[FileChange]) -> None:
        """Apply minimal incremental tree updates without forcing full rebuilds."""
        for change in changed_files:
            if change.change_type is FileChangeType.DELETED:
                self._delete_nodes_for_path(change.path)
                continue

            self.logger.warning(
                "tree_memory_update_from_diff",
                target=change.path,
                phase="persist",
                status="degraded",
                retryable=True,
                error_code="parse_failed",
                details="incremental parse pipeline is not available yet; skipping non-delete update",
            )

    def apply_parse_result(self, parse_result: ParseResult) -> None:
        """Persist parsed file skeletons as file-level tree nodes.

        Why: parser 负责提取结构，TreeMemory 负责把这些结构映射到树状存储契约，
        这样不会把持久化字段构造逻辑泄漏回 sync 层。
        """

        self._clear_query_caches()

        for file_path in parse_result.deleted_paths:
            self._delete_nodes_for_path(file_path)

        if not parse_result.skeletons:
            return

        nodes = [
            self._build_file_node(file_path, skeleton)
            for file_path, skeleton in parse_result.skeletons.items()
        ]

        bulk_upsert = getattr(self.tree_store, "bulk_upsert", None)
        if bulk_upsert is not None:
            bulk_upsert(nodes)
            return

        for node in nodes:
            self.tree_store.upsert(node)

    def _delete_nodes_for_path(self, file_path: str) -> None:
        """Delete matching file nodes through TreeStore when files disappear.

        Why: 删除路径可以在没有 AST 的情况下安全执行；新增/修改若缺少解析结果则只能
        显式降级，避免把不完整状态写回 TreeStore。
        """

        self._clear_query_caches()

        try:
            nodes = self.tree_store.list_nodes()
        except Exception as exc:
            self.logger.warning(
                "tree_memory_update_from_diff",
                target=file_path,
                phase="query",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return

        matching_node_ids = [node.id for node in nodes if node.path == file_path]
        if not matching_node_ids:
            return

        delete = getattr(self.tree_store, "delete", None)
        if delete is None:
            self.logger.warning(
                "tree_memory_update_from_diff",
                target=file_path,
                phase="persist",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details="tree store does not expose delete()",
            )
            return

        for node_id in matching_node_ids:
            delete(node_id)

    def _resolve_project_path(self, file_path: str) -> Path:
        candidate_path = (self.project_root / file_path).resolve()
        project_root = self.project_root.resolve()

        try:
            candidate_path.relative_to(project_root)
        except ValueError as exc:
            self.logger.warning(
                "tree_memory_fetch_source",
                target=file_path,
                phase="validate",
                status="degraded",
                retryable=False,
                error_code="invalid_request",
                details=str(exc),
            )
            raise ValueError(
                f"file_path must stay within project_root: {file_path}"
            ) from exc
        return candidate_path

    def _build_file_node(self, file_path: str, skeleton: FileSkeleton) -> TreeNode:
        file_name = Path(file_path).name
        return TreeNode(
            id=self._file_node_id(file_path),
            level=3,
            path=file_path,
            name=file_name,
            summary=self._build_file_summary(skeleton),
            skeleton=skeleton,
            metadata={
                "language": "python" if file_path.endswith(".py") else "unknown",
                "class_count": len(skeleton.classes),
                "function_count": len(skeleton.functions),
                "import_count": len(skeleton.imports),
            },
        )

    def _safe_get_node(self, node_id: str) -> TreeNode | None:
        get_node = getattr(self.tree_store, "get", None)
        if get_node is None:
            return None

        try:
            return get_node(node_id)
        except Exception as exc:
            self.logger.warning(
                "tree_memory_search_index",
                target=node_id,
                phase="query",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return None

    @staticmethod
    def _coalesce_text(*values: str | None) -> str:
        for value in values:
            if isinstance(value, str) and value:
                return value
        return ""

    @staticmethod
    def _extract_key_files(node: TreeNode | None) -> list[str]:
        if node is None:
            return []
        key_files = node.metadata.get("key_files")
        if not isinstance(key_files, list):
            return []
        return [str(item) for item in key_files]

    @staticmethod
    def _to_relevance_score(distance: float | None) -> float:
        if distance is None:
            return 1.0
        return max(0.0, 1.0 - float(distance))

    @staticmethod
    def _file_node_id(file_path: str) -> str:
        digest = hashlib.sha256(file_path.encode("utf-8")).hexdigest()[:16]
        return f"file:{digest}"

    @staticmethod
    def _build_file_summary(skeleton: FileSkeleton) -> str:
        return (
            "Python 文件骨架："
            f"{len(skeleton.classes)} 个类，"
            f"{len(skeleton.functions)} 个顶层函数，"
            f"{len(skeleton.imports)} 条导入。"
        )

    def _clear_query_caches(self) -> None:
        """Clear read-path caches after any tree mutation.

        Why: Phase 7 可以引入只读缓存来降低查询延迟，但失效点必须绑定到显式写路径，
        否则增量更新后会返回陈旧 skeleton 或搜索结果。
        """

        self._search_cache.clear()
        self._skeleton_cache.clear()
