"""Memory package bootstrap.

Why: 先保持包导入足够轻，避免在 Phase 0/1 就把运行时依赖耦合进包初始化路径。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.7.1"
