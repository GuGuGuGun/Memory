"""Debounced file watching utilities for incremental sync."""

from __future__ import annotations

import asyncio
import importlib
from fnmatch import fnmatch
from pathlib import Path
from typing import Awaitable, Callable

import structlog

from memory.models.sync import FileChange, FileChangeType


def _load_watchdog():
    try:
        events = importlib.import_module("watchdog.events")
        observers = importlib.import_module("watchdog.observers")
        return getattr(events, "FileSystemEventHandler"), getattr(observers, "Observer")
    except ImportError:  # pragma: no cover - exercised by fallback path
        return None, None


FileSystemEventHandler, Observer = _load_watchdog()


class FileWatcher:
    """Watch a project directory and flush debounced file batches to a callback."""

    def __init__(
        self,
        project_root: str | Path,
        ignore_patterns: list[str] | None = None,
        debounce_ms: int = 300,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.root = Path(project_root)
        self.ignore_patterns = ignore_patterns or [
            ".git",
            "__pycache__",
            "node_modules",
            ".venv",
            "*.pyc",
        ]
        self.debounce_ms = debounce_ms
        self.logger = logger or structlog.get_logger("memory.sync.file_watcher")
        self._pending_changes: dict[str, FileChangeType] = {}
        self._flush_handle: asyncio.TimerHandle | None = None
        self._callback: Callable[[list[FileChange]], Awaitable[None]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._observer = None

    @property
    def available(self) -> bool:
        return FileSystemEventHandler is not None and Observer is not None

    async def start(
        self, on_change: Callable[[list[FileChange]], Awaitable[None]]
    ) -> None:
        if not self.available:
            self.logger.error(
                "file_watcher_start",
                target=str(self.root),
                phase="validate",
                status="failed",
                retryable=False,
                error_code="configuration_error",
                details="watchdog is not installed",
            )
            raise RuntimeError("watchdog is required to start FileWatcher")

        self._callback = on_change
        self._loop = asyncio.get_running_loop()
        observer_class = Observer
        if observer_class is None:
            raise RuntimeError("watchdog is required to start FileWatcher")
        self._observer = observer_class()
        self._observer.schedule(
            WATCHDOG_BRIDGE_CLASS(self), str(self.root), recursive=True
        )
        self._observer.start()

    async def stop(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=1)
            self._observer = None

    def record_change(self, path: str | Path, change_type: FileChangeType) -> None:
        relative_path = self._normalize_path(path)
        if relative_path is None:
            return

        merged = self._merge_change(
            self._pending_changes.get(relative_path), change_type
        )
        if merged is None:
            self._pending_changes.pop(relative_path, None)
        else:
            self._pending_changes[relative_path] = merged
        self._schedule_flush()

    async def drain_pending_changes(self) -> list[FileChange]:
        if not self._pending_changes:
            return []

        batch = [
            FileChange(path=path, change_type=change_type)
            for path, change_type in sorted(self._pending_changes.items())
        ]
        self._pending_changes.clear()
        return batch

    def _schedule_flush(self) -> None:
        if self._callback is None or self._loop is None:
            return
        if self._flush_handle is not None:
            self._flush_handle.cancel()
        self._flush_handle = self._loop.call_later(
            self.debounce_ms / 1000,
            lambda: asyncio.create_task(self._flush()),
        )

    async def _flush(self) -> None:
        self._flush_handle = None
        if self._callback is None:
            return
        batch = await self.drain_pending_changes()
        if not batch:
            return
        try:
            await self._callback(batch)
        except Exception as exc:
            self.logger.error(
                "file_watcher_flush",
                target=str(self.root),
                phase="respond",
                status="failed",
                retryable=True,
                changed_files_count=len(batch),
                error_code="internal_error",
                details=str(exc),
            )
            return

        self.logger.info(
            "file_watcher_flush",
            target=str(self.root),
            phase="respond",
            status="completed",
            changed_files_count=len(batch),
        )

    def _normalize_path(self, path: str | Path) -> str | None:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = (self.root / candidate).resolve()
        else:
            candidate = candidate.resolve()

        try:
            relative_path = candidate.relative_to(self.root.resolve())
        except ValueError:
            return None

        if self._should_ignore(relative_path):
            return None
        return relative_path.as_posix()

    def _should_ignore(self, path: Path) -> bool:
        for pattern in self.ignore_patterns:
            if fnmatch(path.name, pattern):
                return True
            if any(fnmatch(part, pattern) for part in path.parts):
                return True
        return False

    @staticmethod
    def _merge_change(
        existing: FileChangeType | None,
        incoming: FileChangeType,
    ) -> FileChangeType | None:
        if existing is None:
            return incoming
        if existing is FileChangeType.CREATED and incoming is FileChangeType.DELETED:
            return None
        if existing is FileChangeType.DELETED and incoming in {
            FileChangeType.CREATED,
            FileChangeType.MODIFIED,
        }:
            return FileChangeType.CREATED
        if existing is FileChangeType.CREATED and incoming is FileChangeType.MODIFIED:
            return FileChangeType.CREATED
        if incoming is FileChangeType.DELETED:
            return FileChangeType.DELETED
        return incoming


class _WatchdogBridgeFallback:
    """Fallback bridge used only to keep imports safe when watchdog is absent."""

    def __init__(self, watcher: FileWatcher) -> None:
        self.watcher = watcher


WATCHDOG_BRIDGE_CLASS = _WatchdogBridgeFallback

if FileSystemEventHandler is not None:

    class _WatchdogBridgeImpl(FileSystemEventHandler):
        """Translate watchdog events into normalized FileChange batches."""

        def __init__(self, watcher: FileWatcher) -> None:
            super().__init__()
            self.watcher = watcher

        def on_created(self, event) -> None:
            if getattr(event, "is_directory", False):
                return
            self.watcher.record_change(event.src_path, FileChangeType.CREATED)

        def on_modified(self, event) -> None:
            if getattr(event, "is_directory", False):
                return
            self.watcher.record_change(event.src_path, FileChangeType.MODIFIED)

        def on_deleted(self, event) -> None:
            if getattr(event, "is_directory", False):
                return
            self.watcher.record_change(event.src_path, FileChangeType.DELETED)

    WATCHDOG_BRIDGE_CLASS = _WatchdogBridgeImpl
