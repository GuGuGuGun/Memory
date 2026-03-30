"""Tree memory persistence adapter."""

from __future__ import annotations

import json
from pathlib import Path

import structlog

from memory.models.tree import TreeNode


class StorageError(RuntimeError):
    """Raised when a storage write cannot be completed safely."""


class TreeStore:
    """Persist and query tree memory nodes from a JSON snapshot."""

    def __init__(
        self, path: Path, logger: structlog.stdlib.BoundLogger | None = None
    ) -> None:
        self.path = path
        self.logger = logger or structlog.get_logger("memory.storage.tree")
        self._snapshot_corrupted = False
        self._cached_nodes: dict[str, TreeNode] | None = None

    def load_nodes(self) -> dict[str, TreeNode]:
        """Load all persisted tree nodes.

        Why: 读取阶段优先降级为空结果而不是直接崩溃，这样即便单个持久化文件损坏，
        服务仍然可以启动并让上层决定是否修复或重建。
        """

        if not self.path.exists():
            return {}

        if self._cached_nodes is not None:
            return dict(self._cached_nodes)

        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            nodes = payload.get("nodes", [])
            self._snapshot_corrupted = False
            loaded_nodes = {node["id"]: TreeNode.model_validate(node) for node in nodes}
            self._cached_nodes = loaded_nodes
            return dict(loaded_nodes)
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            self._snapshot_corrupted = True
            self._cached_nodes = None
            self.logger.warning(
                "tree_store_load",
                target=str(self.path),
                phase="query",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return {}

    def save_nodes(self, nodes: dict[str, TreeNode]) -> None:
        """Persist the full tree node snapshot."""

        payload = {
            "version": 1,
            "nodes": [node.model_dump(mode="json") for node in nodes.values()],
        }
        self._write_payload(payload)
        self._cached_nodes = dict(nodes)

    def upsert(self, node: TreeNode) -> None:
        nodes = self.load_nodes()
        nodes[node.id] = node
        self.save_nodes(nodes)

    def bulk_upsert(self, items: list[TreeNode]) -> None:
        nodes = self.load_nodes()
        for node in items:
            nodes[node.id] = node
        self.save_nodes(nodes)

    def get(self, node_id: str) -> TreeNode | None:
        return self.load_nodes().get(node_id)

    def list_nodes(self) -> list[TreeNode]:
        return list(self.load_nodes().values())

    def delete(self, node_id: str) -> bool:
        nodes = self.load_nodes()
        if node_id not in nodes:
            return False
        del nodes[node_id]
        self.save_nodes(nodes)
        return True

    def _write_payload(self, payload: dict[str, object]) -> None:
        if self._snapshot_corrupted:
            self.logger.error(
                "tree_store_save_blocked",
                target=str(self.path),
                phase="persist",
                status="failed",
                retryable=False,
                error_code="storage_unavailable",
                details="refusing to overwrite corrupted tree snapshot",
            )
            raise StorageError(
                f"refusing to overwrite corrupted tree store: {self.path}"
            )

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            self.logger.error(
                "tree_store_save",
                target=str(self.path),
                phase="persist",
                status="failed",
                retryable=False,
                error_code="storage_unavailable",
                details=str(exc),
            )
            raise StorageError(f"failed to persist tree store: {self.path}") from exc
        self._snapshot_corrupted = False
