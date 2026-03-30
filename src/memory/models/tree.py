"""Tree memory models shared across storage, core, and tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SkeletonMethod(BaseModel):
    """Method signature extracted from a class skeleton."""

    model_config = ConfigDict(extra="forbid")

    name: str
    signature: str
    docstring: str | None = None


class SkeletonFunction(BaseModel):
    """Top-level function signature extracted from a file skeleton."""

    model_config = ConfigDict(extra="forbid")

    name: str
    signature: str
    docstring: str | None = None


class SkeletonClass(BaseModel):
    """Class summary extracted from a file skeleton."""

    model_config = ConfigDict(extra="forbid")

    name: str
    docstring: str | None = None
    methods: list[SkeletonMethod] = Field(default_factory=list)


class FileSkeleton(BaseModel):
    """Dehydrated source structure used for low-token exploration."""

    model_config = ConfigDict(extra="forbid")

    classes: list[SkeletonClass] = Field(default_factory=list)
    functions: list[SkeletonFunction] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)


class TreeNode(BaseModel):
    """Tree memory node representing a project/module/file/code element.

    Why: 这里保留 `name` 与宽松 `metadata`，是为了兼容架构文档里 JSON 示例
    与 dataclass 示例的差异，同时不把存储层细节泄露到共享契约中。
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    level: int = Field(ge=1)
    path: str
    name: str | None = None
    summary: str
    embedding: list[float] | None = None
    skeleton: FileSkeleton | str | None = None
    children: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
