"""Single-writer lock for the knowledge index.

The lock file lives next to the database, under ``state/``. Windows releases
it when the process exits, including a hard kill, so a crashed indexer cannot
leave a stale lock. The index command and the refresh entry point use it.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from llm_wiki.knowledge.output_guard import (
    OutputContext,
    PlannedPath,
    SlotKind,
    canonical_database_path,
    ensure_directory,
    open_checked,
    preflight_outputs,
    require_context,
)

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - development convenience, the target is Windows
    import fcntl


class WriterLock:
    """Non-blocking byte lock. ``acquire`` returns False when another writer holds it."""

    def __init__(self, database: Path, context: OutputContext) -> None:
        self.context = require_context(context)
        self.path = canonical_database_path(database).parent / "state" / "index-writer.lock"
        self._fd: int | None = None

    def acquire(self, wait_seconds: float = 0) -> bool:
        planned = (
            PlannedPath(self.path.parent, SlotKind.DIRECTORY),
            PlannedPath(self.path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        ensure_directory(self.context, self.path.parent, preflight=preflight)
        create = not self.path.exists()
        fd = open_checked(
            self.context,
            self.path,
            access="rwlock",
            preflight=preflight,
            create=create,
            planned_kind=SlotKind.STATE,
        )
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                if os.name == "nt":
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:  # pragma: no cover
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                time.sleep(0.05)
                continue
            self._fd = fd
            return True

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def held_by_other(self) -> bool:
        """True when another process holds the lock. Never keeps the lock."""
        if self._fd is not None:
            return False
        if not self.acquire(0):
            return True
        self.release()
        return False
