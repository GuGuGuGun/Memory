"""Core orchestration services for memory queries and updates."""

from __future__ import annotations

from importlib import import_module
from typing import Any

GraphMemory: Any
MemoryManager: Any
TreeMemory: Any

__all__ = ["GraphMemory", "MemoryManager", "TreeMemory"]


def __getattr__(name: str) -> Any:
    if name == "GraphMemory":
        return getattr(import_module("memory.core.graph_memory"), "GraphMemory")
    if name == "MemoryManager":
        return getattr(import_module("memory.core.memory_manager"), "MemoryManager")
    if name == "TreeMemory":
        return getattr(import_module("memory.core.tree_memory"), "TreeMemory")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
