"""Incremental sync contracts shared by parser and memory manager."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from .graph import GraphEdge, GraphNode
from .tree import FileSkeleton


class FileChangeType(StrEnum):
    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"


class FileChange(BaseModel):
    """Single file-system change unit for incremental updates."""

    model_config = ConfigDict(extra="forbid")

    path: str
    change_type: FileChangeType


class ParseFailure(BaseModel):
    """Single-file parse failure captured without aborting the whole batch.

    Why: Phase 5 的关键要求是“局部失败不阻塞整批更新”，因此失败信息也要进入
    共享契约，方便上层统一记录与验证，而不是散落在日志字符串里。
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    code: str
    message: str


class ParseResult(BaseModel):
    """Incremental parse output consumed by later orchestration layers.

    Why: 当前阶段只冻结“增量解析会产出哪些结构”，不提前绑定具体 AST 实现，
    这样 Phase 5 可以在不破坏契约的情况下替换解析细节。
    """

    model_config = ConfigDict(extra="forbid")

    skeletons: dict[str, FileSkeleton] = Field(default_factory=dict)
    graph_nodes: list[GraphNode] = Field(default_factory=list)
    graph_edges: list[GraphEdge] = Field(default_factory=list)
    deleted_paths: list[str] = Field(default_factory=list)
    failures: list[ParseFailure] = Field(default_factory=list)
