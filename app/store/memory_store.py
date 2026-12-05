"""Stateless-safe Store interface with thread-safe in-memory + JSON snapshot backend."""

from __future__ import annotations

import json
import os
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.config import get_settings


class VersionConflictError(Exception):
    """Raised when an optimistic-concurrency write carries a stale base_version."""

    def __init__(self, expected: int, actual: int):
        self.expected = expected
        self.actual = actual
        super().__init__(f"Memory version conflict: base_version={expected}, current={actual}")


class Store(ABC):
    @abstractmethod
    def get(self, collection: str, item_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def put(self, collection: str, item_id: str, data: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def list(self, collection: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def delete(self, collection: str, item_id: str) -> bool: ...

    @abstractmethod
    def get_memory_version(self) -> int: ...

    @abstractmethod
    def append_memory(
        self, entry: dict[str, Any], base_version: int | None = None
    ) -> dict[str, Any]: ...

    @abstractmethod
    def list_memory(self) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update_memory_status(self, entry_id: str, status: str) -> None: ...

    @abstractmethod
    def update_memory_fields(self, entry_id: str, updates: dict[str, Any]) -> dict[str, Any] | None: ...

    @abstractmethod
    def append_activity(self, event: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def list_activity(self, limit: int = 50) -> list[dict[str, Any]]: ...


class MemorySnapshotStore(Store):
    """In-memory store with atomic JSON snapshot persistence (Cloud Run min=1, max=1)."""

    def __init__(self, snapshot_path: str = "data/snapshot.json") -> None:
        self._lock = threading.RLock()
        self._snapshot_path = Path(snapshot_path)
        self._collections: dict[str, dict[str, dict[str, Any]]] = {}
        self._memory: list[dict[str, Any]] = []
        self._activity: list[dict[str, Any]] = []
        self._memory_version: int = 0
        self._load_snapshot()

    def _load_snapshot(self) -> None:
        if not self._snapshot_path.exists():
            return
        try:
            raw = json.loads(self._snapshot_path.read_text(encoding="utf-8"))
            self._collections = raw.get("collections", {})
            self._memory = raw.get("memory", [])
            self._activity = raw.get("activity", [])
            self._memory_version = raw.get("memory_version", len(self._memory))
        except Exception:
            # Start clean if snapshot is corrupted
            self._collections = {}
            self._memory = []
            self._activity = []
            self._memory_version = 0

    def _save_snapshot(self) -> None:
        self._snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._snapshot_path.with_suffix(".tmp")
        payload = {
            "memory_version": self._memory_version,
            "collections": self._collections,
            "memory": self._memory,
            "activity": self._activity[-200:],
        }
        data = json.dumps(payload, indent=2)
        for attempt in range(3):
            try:
                tmp.write_text(data, encoding="utf-8")
                os.replace(tmp, self._snapshot_path)
                return
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.03 * (attempt + 1))
        try:
            self._snapshot_path.write_text(data, encoding="utf-8")
        except PermissionError:
            pass

    def get(self, collection: str, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._collections.get(collection, {}).get(item_id)
            return json.loads(json.dumps(item)) if item is not None else None

    def put(self, collection: str, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._collections.setdefault(collection, {})[item_id] = json.loads(json.dumps(data))
            self._save_snapshot()
            return json.loads(json.dumps(data))

    def list(self, collection: str) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._collections.get(collection, {}).values())
            return json.loads(json.dumps(items))

    def delete(self, collection: str, item_id: str) -> bool:
        with self._lock:
            col = self._collections.get(collection, {})
            if item_id in col:
                del col[item_id]
                self._save_snapshot()
                return True
            return False

    def get_memory_version(self) -> int:
        with self._lock:
            return self._memory_version

    def append_memory(
        self, entry: dict[str, Any], base_version: int | None = None
    ) -> dict[str, Any]:
        with self._lock:
            if base_version is not None and base_version != self._memory_version:
                raise VersionConflictError(expected=base_version, actual=self._memory_version)
            self._memory_version += 1
            stored = json.loads(json.dumps(entry))
            stored["version"] = self._memory_version
            self._memory.append(stored)
            self._save_snapshot()
            return json.loads(json.dumps(stored))

    def list_memory(self) -> list[dict[str, Any]]:
        with self._lock:
            return json.loads(json.dumps(self._memory))

    def update_memory_status(self, entry_id: str, status: str) -> None:
        with self._lock:
            for item in self._memory:
                if item.get("id") == entry_id:
                    item["status"] = status
                    self._save_snapshot()
                    return

    def update_memory_fields(self, entry_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            for item in self._memory:
                if item.get("id") == entry_id:
                    for k, v in updates.items():
                        if k in ("status", "last_confirmed", "embedding"):
                            item[k] = v
                    self._save_snapshot()
                    return json.loads(json.dumps(item))
            return None

    def append_activity(self, event: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            stored = json.loads(json.dumps(event))
            self._activity.append(stored)
            if len(self._activity) > 200:
                self._activity = self._activity[-200:]
            self._save_snapshot()
            return json.loads(json.dumps(stored))

    def list_activity(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return json.loads(json.dumps(self._activity[-limit:][::-1]))


_store_singleton: Store | None = None


def get_store() -> Store:
    global _store_singleton
    if _store_singleton is None:
        settings = get_settings()
        _store_singleton = MemorySnapshotStore(snapshot_path=settings.snapshot_path)
    return _store_singleton
