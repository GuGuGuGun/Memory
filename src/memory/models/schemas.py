"""MCP request/response schemas for the documented tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

from .graph import DependencyGraph, GraphEdgeType, GraphNodeType
from .tree import FileSkeleton


class ErrorResponse(BaseModel):
    """Stable error payload shape for future MCP tool failures."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    target: str | None = None
    details: dict[str, Any] | None = None
    retryable: bool = False


class SearchIndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str


class SearchIndexResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module_path: str
    module_name: str
    summary: str
    relevance_score: float
    key_files: list[str] = Field(default_factory=list)


class SearchIndexResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: list[SearchIndexResult] = Field(default_factory=list)


class GetSkeletonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_paths: list[str] = Field(min_length=1)


class GetSkeletonResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skeletons: dict[str, FileSkeleton] = Field(default_factory=dict)


class GetDependencyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_name: str
    degree: int = Field(default=1, ge=1)


class DependencyTargetSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: GraphNodeType
    module: str


class DependencyNeighborSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: GraphNodeType
    module: str
    relation: GraphEdgeType


class GetDependencyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: DependencyTargetSchema
    callers: list[DependencyNeighborSchema] = Field(default_factory=list)
    callees: list[DependencyNeighborSchema] = Field(default_factory=list)

    @classmethod
    def from_dependency_graph(cls, graph: DependencyGraph) -> "GetDependencyResponse":
        return cls(
            target=DependencyTargetSchema(
                name=graph.target.name,
                type=graph.target.type,
                module=graph.target.module,
            ),
            callers=[
                DependencyNeighborSchema(
                    name=item.name,
                    type=item.type,
                    module=item.module,
                    relation=item.relation or GraphEdgeType.CALLS,
                )
                for item in graph.callers
            ],
            callees=[
                DependencyNeighborSchema(
                    name=item.name,
                    type=item.type,
                    module=item.module,
                    relation=item.relation or GraphEdgeType.CALLS,
                )
                for item in graph.callees
            ],
        )


class FetchSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_line_range(self) -> "FetchSourceRequest":
        if (
            self.start_line is not None
            and self.end_line is not None
            and self.end_line < self.start_line
        ):
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class FetchSourceResponse(RootModel[str]):
    """Keep fetch_source output as pure text to match the architecture document."""
