"""Vector refresh helpers for incremental sync batches."""

from __future__ import annotations

import hashlib
from pathlib import Path

import structlog

from memory.models.sync import ParseResult
from memory.models.tree import (
    FileSkeleton,
    SkeletonClass,
    SkeletonFunction,
    SkeletonMethod,
)
from memory.storage.vector_store import VectorDocument


class EmbeddingSystem:
    """Build deterministic vector documents from parsed file structures.

    Why: Phase 5 先把“增量文档如何进入向量索引”独立出来，避免把文档拼装逻辑
    塞进 MemoryManager 或 TreeMemory，导致 orchestration 与表示层耦合。
    """

    def __init__(
        self, vector_store, logger: structlog.stdlib.BoundLogger | None = None
    ):
        self.vector_store = vector_store
        self.logger = logger or structlog.get_logger("memory.sync.embedding")

    def apply_parse_result(self, parse_result: ParseResult) -> None:
        deleted_ids = [self._document_id(path) for path in parse_result.deleted_paths]
        if deleted_ids:
            deleted = self.vector_store.delete(deleted_ids)
            if not deleted:
                self.logger.warning(
                    "embedding_delete_documents",
                    target=",".join(parse_result.deleted_paths),
                    phase="persist",
                    status="degraded",
                    retryable=True,
                    error_code="storage_unavailable",
                    details="vector store delete returned False",
                )

        documents = [
            self._build_document(file_path, skeleton)
            for file_path, skeleton in parse_result.skeletons.items()
        ]
        if not documents:
            return

        upserted = self.vector_store.upsert(documents)
        if not upserted:
            self.logger.warning(
                "embedding_upsert_documents",
                target=",".join(sorted(parse_result.skeletons)),
                phase="persist",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details="vector store upsert returned False",
            )

    def _build_document(self, file_path: str, skeleton: FileSkeleton) -> VectorDocument:
        module_path = self._build_module_path(file_path)
        module_name = Path(file_path).stem
        return VectorDocument(
            id=self._document_id(file_path),
            document=self._render_document(file_path, skeleton),
            metadata={
                "module_path": module_path,
                "module_name": module_name,
                "file_path": file_path,
                "key_files": [Path(file_path).name],
            },
        )

    def _render_document(self, file_path: str, skeleton: FileSkeleton) -> str:
        sections = [f"File: {file_path}"]
        if skeleton.imports:
            sections.append("Imports: " + ", ".join(skeleton.imports))
        if skeleton.classes:
            sections.append(
                "Classes: "
                + "; ".join(self._render_class(item) for item in skeleton.classes)
            )
        if skeleton.functions:
            sections.append(
                "Functions: "
                + "; ".join(self._render_function(item) for item in skeleton.functions)
            )
        return "\n".join(sections)

    @staticmethod
    def _render_class(item: SkeletonClass) -> str:
        methods = ", ".join(
            EmbeddingSystem._render_method(method) for method in item.methods
        )
        if methods:
            return f"{item.name} [{methods}]"
        return item.name

    @staticmethod
    def _render_function(item: SkeletonFunction) -> str:
        return item.signature

    @staticmethod
    def _render_method(item: SkeletonMethod) -> str:
        return item.signature

    @staticmethod
    def _document_id(file_path: str) -> str:
        digest = hashlib.sha256(file_path.encode("utf-8")).hexdigest()[:16]
        return f"file:{digest}"

    @staticmethod
    def _build_module_path(file_path: str) -> str:
        parent = Path(file_path).parent.as_posix()
        if parent in {"", "."}:
            return file_path
        return parent
