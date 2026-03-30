"""Graph memory models shared across the service boundary."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GraphNodeType(StrEnum):
    MODULE = "Module"
    CLASS = "Class"
    FUNCTION = "Function"


class GraphEdgeType(StrEnum):
    CALLS = "CALLS"
    DEPENDS_ON = "DEPENDS_ON"
    INHERITS = "INHERITS"
    CONTAINS = "CONTAINS"
    HAS_METHOD = "HAS_METHOD"


class GraphNode(BaseModel):
    """Logical code entity stored in graph memory."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: GraphNodeType
    name: str
    module: str
    signature: str | None = None
    docstring: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class GraphEdge(BaseModel):
    """Relation edge between graph nodes."""

    model_config = ConfigDict(extra="forbid")

    source: str
    target: str
    type: GraphEdgeType
    metadata: dict[str, Any] = Field(default_factory=dict)


class DependencyRelationNode(BaseModel):
    """Minimal dependency query node exposed to callers."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: GraphNodeType
    module: str
    relation: GraphEdgeType | None = None


class DependencyGraph(BaseModel):
    """Caller/callee graph returned by dependency queries."""

    model_config = ConfigDict(extra="forbid")

    target: DependencyRelationNode
    callers: list[DependencyRelationNode] = Field(default_factory=list)
    callees: list[DependencyRelationNode] = Field(default_factory=list)
