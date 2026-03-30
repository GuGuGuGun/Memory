"""Vector index adapter with graceful degradation."""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib
from pathlib import Path
from typing import Any

import structlog


def _load_chromadb_module():
    try:
        return importlib.import_module("chromadb")
    except ImportError:  # pragma: no cover - exercised via fallback behavior
        return None


chromadb = _load_chromadb_module()


@dataclass(frozen=True)
class VectorDocument:
    id: str
    document: str
    metadata: dict[str, Any] = field(default_factory=dict)
    embedding: list[float] | None = None


@dataclass(frozen=True)
class VectorSearchHit:
    id: str
    document: str
    metadata: dict[str, Any]
    distance: float | None = None


class VectorStore:
    """Thin Chroma adapter that keeps the missing-dependency path explicit."""

    def __init__(
        self,
        path: Path,
        *,
        collection_name: str = "memory",
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.path = path
        self.collection_name = collection_name
        self.logger = logger or structlog.get_logger("memory.storage.vector")
        self._collection = None

    @property
    def available(self) -> bool:
        return chromadb is not None

    def upsert(self, documents: list[VectorDocument]) -> bool:
        if not documents:
            return True
        collection = self._get_collection()
        if collection is None:
            return False

        # --- 新增的 metadata 清洗逻辑 ---
        sanitized_metadatas = []
        for item in documents:
            clean_meta = {}
            if item.metadata:
                for key, value in item.metadata.items():
                    # 如果是列表或元组，转换成逗号分隔的字符串，例如 ['__init__.py'] 变成 "__init__.py"
                    if isinstance(value, (list, tuple)):
                        clean_meta[key] = ", ".join(map(str, value))
                    # 如果是字典，直接转成字符串格式
                    elif isinstance(value, dict):
                        clean_meta[key] = str(value)
                    # ChromaDB 也不接受 None 值，将其转换为空字符串
                    elif value is None:
                        clean_meta[key] = ""
                    # 其他正常的 str, int, float, bool 直接保留
                    else:
                        clean_meta[key] = value
            sanitized_metadatas.append(clean_meta)
        # ---------------------------------

        collection.upsert(
            ids=[item.id for item in documents],
            documents=[item.document for item in documents],
            metadatas=sanitized_metadatas,  # <-- 这里改为传入清洗后的 metadata
            embeddings=[item.embedding for item in documents]
            if all(item.embedding is not None for item in documents)
            else None,
        )
        return True

    def query(self, query_text: str, limit: int = 5) -> list[VectorSearchHit]:
        collection = self._get_collection()
        if collection is None:
            return []

        result = collection.query(query_texts=[query_text], n_results=limit)
        ids = result.get("ids", [[]])[0]
        documents = result.get("documents", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        return [
            VectorSearchHit(
                id=item_id,
                document=document,
                metadata=metadata or {},
                distance=distance,
            )
            for item_id, document, metadata, distance in zip(
                ids, documents, metadatas, distances, strict=False
            )
        ]

    def delete(self, ids: list[str]) -> bool:
        if not ids:
            return True

        collection = self._get_collection()
        if collection is None:
            return False

        collection.delete(ids=ids)
        return True

    def _get_collection(self):
        if chromadb is None:
            self.logger.warning(
                "vector_store_unavailable",
                target=str(self.path),
                phase="validate",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details="chromadb is not installed",
            )
            return None

        if self._collection is None:
            self.path.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=str(self.path))
            self._collection = client.get_or_create_collection(
                name=self.collection_name
            )
        return self._collection
