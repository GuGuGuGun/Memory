"""Graph memory persistence adapter."""

from __future__ import annotations

import json
import importlib
from collections import deque
from pathlib import Path
from typing import Any

import structlog

from memory.models.graph import (
    DependencyGraph,
    DependencyRelationNode,
    GraphEdge,
    GraphEdgeType,
    GraphNode,
)


def _load_networkx_dependencies():
    try:
        nx_module = importlib.import_module("networkx")
        json_graph_module = importlib.import_module("networkx.readwrite.json_graph")
        return nx_module, getattr(json_graph_module, "node_link_data")
    except ImportError:  # pragma: no cover - exercised via fallback behavior
        return None, None


nx, node_link_data = _load_networkx_dependencies()


class StorageError(RuntimeError):
    """Raised when graph persistence cannot be completed safely."""


class GraphStore:
    """Persist graph memory in a JSON node-link compatible format."""

    def __init__(
        self, path: Path, logger: structlog.stdlib.BoundLogger | None = None
    ) -> None:
        self.path = path
        self.logger = logger or structlog.get_logger("memory.storage.graph")
        self._snapshot_corrupted = False
        self._cached_nodes: dict[str, GraphNode] | None = None
        self._cached_edges: list[GraphEdge] | None = None

    def load_snapshot(self) -> tuple[dict[str, GraphNode], list[GraphEdge]]:
        if not self.path.exists():
            return {}, []

        if self._cached_nodes is not None and self._cached_edges is not None:
            return dict(self._cached_nodes), list(self._cached_edges)

        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            nodes = {
                item["id"]: GraphNode.model_validate(item)
                for item in payload.get("nodes", [])
            }
            edges = [
                GraphEdge.model_validate(
                    {
                        "source": item["source"],
                        "target": item["target"],
                        "type": item["type"],
                        "metadata": item.get("metadata", {}),
                    }
                )
                for item in payload.get("edges", [])
            ]
            self._snapshot_corrupted = False
            self._cached_nodes = nodes
            self._cached_edges = edges
            return dict(nodes), list(edges)
        except (json.JSONDecodeError, OSError, ValueError, KeyError) as exc:
            self._snapshot_corrupted = True
            self._cached_nodes = None
            self._cached_edges = None
            self.logger.warning(
                "graph_store_load",
                target=str(self.path),
                phase="query",
                status="degraded",
                retryable=True,
                error_code="storage_unavailable",
                details=str(exc),
            )
            return {}, []

    def save_snapshot(self, nodes: list[GraphNode], edges: list[GraphEdge]) -> None:
        if self._snapshot_corrupted:
            self.logger.error(
                "graph_store_save_blocked",
                target=str(self.path),
                phase="persist",
                status="failed",
                retryable=False,
                error_code="storage_unavailable",
                details="refusing to overwrite corrupted graph snapshot",
            )
            raise StorageError(
                f"refusing to overwrite corrupted graph store: {self.path}"
            )

        payload = self._build_payload(nodes, edges)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            self.logger.error(
                "graph_store_save",
                target=str(self.path),
                phase="persist",
                status="failed",
                retryable=False,
                error_code="storage_unavailable",
                details=str(exc),
            )
            raise StorageError(f"failed to persist graph store: {self.path}") from exc
        self._snapshot_corrupted = False
        self._cached_nodes = {node.id: node for node in nodes}
        self._cached_edges = list(edges)

    def upsert_nodes(self, items: list[GraphNode]) -> None:
        nodes, edges = self.load_snapshot()
        for node in items:
            nodes[node.id] = node
        self.save_snapshot(list(nodes.values()), edges)

    def add_edges(self, items: list[GraphEdge]) -> None:
        nodes, edges = self.load_snapshot()
        existing = {(edge.source, edge.target, edge.type): edge for edge in edges}
        for edge in items:
            existing[(edge.source, edge.target, edge.type)] = edge
        self.save_snapshot(list(nodes.values()), list(existing.values()))

    def delete_modules(self, modules: list[str] | set[str]) -> None:
        """Remove all nodes and edges owned by the provided modules."""

        if not modules:
            return
        self.replace_for_modules(set(modules), [], [])

    def replace_for_modules(
        self,
        modules: list[str] | set[str],
        nodes_for_modules: list[GraphNode],
        edges_for_modules: list[GraphEdge],
    ) -> None:
        """Replace graph artifacts for the provided module set atomically."""

        module_set = set(modules)
        nodes, edges = self.load_snapshot()
        remaining_nodes = {
            node_id: node
            for node_id, node in nodes.items()
            if node.module not in module_set
        }
        removed_node_ids = set(nodes) - set(remaining_nodes)
        remaining_edges = [
            edge
            for edge in edges
            if edge.source not in removed_node_ids
            and edge.target not in removed_node_ids
        ]

        for node in nodes_for_modules:
            remaining_nodes[node.id] = node

        deduped_edges = {
            (edge.source, edge.target, edge.type): edge for edge in remaining_edges
        }
        for edge in edges_for_modules:
            deduped_edges[(edge.source, edge.target, edge.type)] = edge

        self.save_snapshot(list(remaining_nodes.values()), list(deduped_edges.values()))

    def query_dependencies(
        self, target_name: str, degree: int = 1
    ) -> DependencyGraph | None:
        nodes, edges = self.load_snapshot()
        target = next(
            (node for node in nodes.values() if node.name == target_name), None
        )
        if target is None:
            return None

        callers = self._collect_neighbors(
            nodes, edges, target.id, degree, incoming=True
        )
        callees = self._collect_neighbors(
            nodes, edges, target.id, degree, incoming=False
        )
        return DependencyGraph(
            target=DependencyRelationNode(
                name=target.name,
                type=target.type,
                module=target.module,
            ),
            callers=callers,
            callees=callees,
        )

    def _collect_neighbors(
        self,
        nodes: dict[str, GraphNode],
        edges: list[GraphEdge],
        target_id: str,
        degree: int,
        *,
        incoming: bool,
    ) -> list[DependencyRelationNode]:
        collected: list[DependencyRelationNode] = []
        visited: set[str] = {target_id}
        queue: deque[tuple[str, int]] = deque([(target_id, 0)])

        while queue:
            current_id, depth = queue.popleft()
            if depth >= degree:
                continue

            for edge in edges:
                source_id = edge.target if incoming else edge.source
                neighbor_id = edge.source if incoming else edge.target
                if source_id != current_id or neighbor_id in visited:
                    continue
                neighbor = nodes.get(neighbor_id)
                if neighbor is None:
                    continue
                visited.add(neighbor_id)
                queue.append((neighbor_id, depth + 1))
                collected.append(
                    DependencyRelationNode(
                        name=neighbor.name,
                        type=neighbor.type,
                        module=neighbor.module,
                        relation=edge.type,
                    )
                )

        return collected

    def _build_payload(
        self, nodes: list[GraphNode], edges: list[GraphEdge]
    ) -> dict[str, Any]:
        if nx is not None and node_link_data is not None:
            graph = nx.DiGraph()
            for node in nodes:
                graph.add_node(node.id, **node.model_dump(mode="json"))
            for edge in edges:
                graph.add_edge(
                    edge.source,
                    edge.target,
                    type=edge.type.value,
                    metadata=edge.metadata,
                )
            return node_link_data(graph, edges="edges")

        return {
            "directed": True,
            "multigraph": False,
            "graph": {},
            "nodes": [node.model_dump(mode="json") for node in nodes],
            "edges": [
                {
                    "source": edge.source,
                    "target": edge.target,
                    "type": edge.type.value,
                    "metadata": edge.metadata,
                }
                for edge in edges
            ],
        }
