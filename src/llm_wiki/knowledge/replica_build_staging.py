"""Ownership tracking for restricted-replica build artifacts."""

from __future__ import annotations

from pathlib import Path


class ReplicaBuildStagingError(ValueError):
    """Staging path conflicts with pre-existing files."""


def snapshot_directories(root: Path) -> set[Path]:
    """Return resolved directory paths under root, including root when it exists."""
    if not root.exists():
        return set()
    resolved_root = root.resolve()
    found = {resolved_root}
    for child in root.rglob("*"):
        if child.is_dir():
            found.add(child.resolve())
    return found


class ReplicaBuildStaging:
    """Track files and directories created during one build attempt."""

    def __init__(self) -> None:
        self._owned: set[Path] = set()

    @staticmethod
    def assert_sqlite_family_absent(database: Path) -> None:
        candidates = (
            database,
            database.with_name(database.name + "-wal"),
            database.with_name(database.name + "-shm"),
            database.with_name(database.name + "-journal"),
        )
        for path in candidates:
            if path.exists():
                raise ReplicaBuildStagingError(
                    f"sqlite database family member already exists: {path}"
                )

    def record_file(self, path: Path) -> None:
        resolved = path.resolve()
        if resolved.exists() and resolved.is_file():
            self._owned.add(resolved)

    def record_target_file(self, path: Path) -> None:
        """Track a file path that may be created later so rollback can remove it."""
        self._owned.add(path.resolve())

    def record_target_directory(self, path: Path) -> None:
        """Track a directory path that may be created later so rollback can remove it."""
        self._owned.add(path.resolve())

    def record_directories_created(self, vault_root: Path, before: set[Path], after: set[Path]) -> None:
        for path in after - before:
            self._owned.add(path)

    def mkdir_tracked(self, vault_root: Path, directory: Path) -> None:
        """Create directory ancestors and record only directories that did not exist before."""
        vault_resolved = vault_root.resolve()
        target = directory.resolve()
        try:
            target.relative_to(vault_resolved)
        except ValueError as exc:
            raise ReplicaBuildStagingError(
                f"directory {directory} is outside vault root {vault_root}"
            ) from exc
        before = snapshot_directories(vault_root)
        target.mkdir(parents=True, exist_ok=True)
        after = snapshot_directories(vault_root)
        self.record_directories_created(vault_root, before, after)

    def rollback(self) -> None:
        owned_files = {path for path in self._owned if path.exists() and path.is_file()}
        files = sorted(owned_files, key=lambda item: len(item.parts), reverse=True)
        for path in files:
            try:
                path.unlink()
            except OSError:
                continue
        owned_dirs = {path for path in self._owned if path.exists() and path.is_dir()}
        directories = sorted(owned_dirs, key=lambda item: len(item.parts), reverse=True)
        for path in directories:
            try:
                path.rmdir()
            except OSError:
                continue
