"""Sandboxed vault walker. Reads markdown; never follows links out of the vault.

Filesystem threat model
-----------------------
This module skips symlinks, junctions, and other reparse points discovered during
directory walks, and it validates that an opened file descriptor still resolves
under the vault root. That closes the common check-then-open race against a
static or slowly changing tree.

It does **not** claim an unconditional filesystem sandbox. A concurrent
adversary with write access to the vault tree can still race between validation
and a later read, or replace a file with a reparse point after the walker has
listed it. Defending against that class of attacker requires OS-level controls
outside this package. SQLite retrieval therefore also re-validates paths before
serving note content.

Symlinks, junctions, and other confirmed reparse points are legitimate
exclusions. Errors from resolve, directory/file checks, stat, and reparse-point
checks are not. Those errors are recorded as scan failures so previously
indexed files are preserved and retrieval can fail closed.
"""

from __future__ import annotations

import os
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pathspec

from llm_wiki.knowledge.config import Settings

# stat.FILE_ATTRIBUTE_REPARSE_POINT exists on Windows. 0x400 is the Win32 value.
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_HARD_EXCLUDE_NAMES = frozenset({".obsidian", ".git", ".trash"})
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_NAME_NORMALIZED = 0x8
_FILE_NAME_OPENED = 0x0


@dataclass(frozen=True)
class VaultFile:
    path: Path
    rel: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class ScanFailure:
    path: str
    error: str


class VaultPathError(ValueError):
    """A caller-supplied path is not a safe vault-relative path."""


class VaultScanError(OSError):
    """Directory traversal could not complete safely."""

    def __init__(self, message: str, failures: list[ScanFailure]):
        super().__init__(message)
        self.failures = failures


class VaultOpenError(OSError):
    """A vault file could not be opened under the sandbox rules."""


def vault_root(vault: Path) -> Path:
    root = vault.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    return root


def _os_error(exc: OSError) -> str:
    return f"{type(exc).__name__}: {exc}"


def _classify_entry(entry: os.DirEntry) -> tuple[str, str | None]:
    """Classify a directory entry as reparse, normal, or error.

    An OSError is an error. It is not treated as a reparse point, because that
    would silently drop previously indexed files.
    """
    try:
        if entry.is_symlink():
            return "reparse", None
    except OSError as exc:
        return "error", _os_error(exc)
    is_junction = getattr(entry, "is_junction", None)
    if is_junction is not None:
        try:
            if is_junction():
                return "reparse", None
        except OSError as exc:
            return "error", _os_error(exc)
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError as exc:
        return "error", _os_error(exc)
    attributes = getattr(info, "st_file_attributes", 0) or 0
    if attributes & _REPARSE_POINT:
        return "reparse", None
    return "normal", None


def _classify_path(path: Path) -> tuple[str, str | None]:
    """Classify a path as reparse, normal, or error. OSError is not a reparse point."""
    try:
        if path.is_symlink():
            return "reparse", None
    except OSError as exc:
        return "error", _os_error(exc)
    try:
        info = path.lstat()
    except OSError as exc:
        return "error", _os_error(exc)
    attributes = getattr(info, "st_file_attributes", 0) or 0
    if attributes & _REPARSE_POINT:
        return "reparse", None
    return "normal", None


def _hard_excluded(rel: str) -> bool:
    return any(part.startswith(".") or part in _HARD_EXCLUDE_NAMES for part in rel.split("/"))


def _specs(settings: Settings) -> tuple[pathspec.PathSpec, pathspec.PathSpec]:
    include = pathspec.PathSpec.from_lines("gitignore", settings.include)
    exclude = pathspec.PathSpec.from_lines("gitignore", settings.exclude)
    return include, exclude


def _included(
    rel: str,
    include: pathspec.PathSpec,
    exclude: pathspec.PathSpec,
) -> bool:
    if _hard_excluded(rel) or not rel.endswith(".md"):
        return False
    return include.match_file(rel) and not exclude.match_file(rel)


def eligible(rel: str, settings: Settings) -> bool:
    include, exclude = _specs(settings)
    return _included(rel, include, exclude)


def iter_markdown(vault: Path, settings: Settings):
    """Yield eligible markdown files. Confirmed reparse points are skipped.

    Raises VaultScanError when the walk cannot prove it saw the whole tree.
    Callers must treat a partial scan as incomplete and must not delete index
    rows for unscanned files.
    """
    root = vault_root(vault)
    include, exclude = _specs(settings)
    failures: list[ScanFailure] = []
    yield from _walk(root, root, include, exclude, failures, "")
    if failures:
        raise VaultScanError(
            f"vault scan incomplete: {len(failures)} path"
            f"{'' if len(failures) == 1 else 's'} failed",
            failures,
        )


def scan_markdown(vault: Path, settings: Settings) -> tuple[list[VaultFile], list[ScanFailure]]:
    """Return files and scan failures without raising on partial scans."""
    root = vault_root(vault)
    include, exclude = _specs(settings)
    failures: list[ScanFailure] = []
    files = list(_walk(root, root, include, exclude, failures, ""))
    return files, failures


def _record(failures: list[ScanFailure], path: str, exc: OSError) -> None:
    failures.append(ScanFailure(path=path, error=_os_error(exc)))


def _walk(
    root: Path,
    directory: Path,
    include: pathspec.PathSpec,
    exclude: pathspec.PathSpec,
    failures: list[ScanFailure],
    rel_prefix: str,
):
    try:
        iterator = os.scandir(directory)
    except OSError as exc:
        # An empty prefix means the vault root itself. Preservation treats that
        # as covering every indexed path.
        _record(failures, rel_prefix, exc)
        return
    with iterator:
        for entry in iterator:
            name = entry.name
            if name.startswith(".") or name in _HARD_EXCLUDE_NAMES:
                continue
            child_rel = unicodedata.normalize(
                "NFC", f"{rel_prefix}/{name}" if rel_prefix else name
            )
            status, error = _classify_entry(entry)
            if status == "error":
                failures.append(ScanFailure(path=child_rel, error=error or "reparse check failed"))
                continue
            if status == "reparse":
                continue
            try:
                resolved = Path(entry.path).resolve(strict=True)
            except OSError as exc:
                _record(failures, child_rel, exc)
                continue
            try:
                inside = resolved.is_relative_to(root)
            except (OSError, ValueError) as exc:
                if isinstance(exc, OSError):
                    _record(failures, child_rel, exc)
                else:
                    failures.append(ScanFailure(path=child_rel, error=f"ValueError: {exc}"))
                continue
            if not inside:
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError as exc:
                _record(failures, child_rel, exc)
                continue
            try:
                is_file = entry.is_file(follow_symlinks=False)
            except OSError as exc:
                _record(failures, child_rel, exc)
                continue
            if is_dir:
                yield from _walk(root, resolved, include, exclude, failures, child_rel)
            elif is_file and name.lower().endswith(".md"):
                try:
                    rel = unicodedata.normalize("NFC", resolved.relative_to(root).as_posix())
                except ValueError as exc:
                    failures.append(ScanFailure(path=child_rel, error=f"ValueError: {exc}"))
                    continue
                if not _included(rel, include, exclude):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    _record(failures, rel, exc)
                    continue
                path_status, path_error = _classify_path(resolved)
                if path_status == "error":
                    failures.append(
                        ScanFailure(path=rel, error=path_error or "reparse check failed")
                    )
                    continue
                if path_status == "reparse":
                    continue
                yield VaultFile(
                    path=resolved,
                    rel=rel,
                    size=info.st_size,
                    mtime_ns=info.st_mtime_ns,
                )


def _final_path_from_fd(fd: int) -> Path | None:
    """Best-effort resolved path for an open file descriptor."""
    if os.name == "nt":
        try:
            import ctypes
            import msvcrt
            from ctypes import wintypes

            handle = msvcrt.get_osfhandle(fd)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            GetFinalPathNameByHandleW = kernel32.GetFinalPathNameByHandleW
            GetFinalPathNameByHandleW.argtypes = [
                wintypes.HANDLE,
                wintypes.LPWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
            ]
            GetFinalPathNameByHandleW.restype = wintypes.DWORD
            length = GetFinalPathNameByHandleW(handle, None, 0, _FILE_NAME_NORMALIZED)
            if length == 0:
                length = GetFinalPathNameByHandleW(handle, None, 0, _FILE_NAME_OPENED)
            if length == 0:
                return None
            buffer = ctypes.create_unicode_buffer(length + 1)
            written = GetFinalPathNameByHandleW(handle, buffer, length + 1, _FILE_NAME_NORMALIZED)
            if written == 0:
                written = GetFinalPathNameByHandleW(handle, buffer, length + 1, _FILE_NAME_OPENED)
            if written == 0:
                return None
            text = buffer.value
            if text.startswith("\\\\?\\UNC\\"):
                text = "\\\\" + text[8:]
            elif text.startswith("\\\\?\\"):
                text = text[4:]
            return Path(text)
        except OSError:
            return None
    try:
        return Path(f"/proc/self/fd/{fd}").resolve()
    except OSError:
        return None


def open_vault_bytes(root: Path, path: Path, *, max_bytes: int) -> tuple[bytes, os.stat_result]:
    """Open a vault file and validate the live handle still resolves under root.

    Rejects symlinks/reparse points before open when detectable. After open,
    compares the handle's final path to the vault root. Concurrent adversarial
    filesystem mutation remains outside the threat model; see module docstring.
    """
    root = root.resolve(strict=True)
    candidate = Path(path)
    status, error = _classify_path(candidate)
    if status == "reparse":
        raise VaultOpenError(f"refusing reparse point: {candidate}")
    if status == "error":
        raise VaultOpenError(f"cannot inspect path: {candidate}: {error}")
    try:
        fd = os.open(os.fspath(candidate), _OPEN_FLAGS)
    except OSError as exc:
        raise VaultOpenError(f"open failed: {candidate}: {exc}") from exc
    try:
        info = os.fstat(fd)
        attributes = getattr(info, "st_file_attributes", 0) or 0
        if attributes & _REPARSE_POINT:
            raise VaultOpenError(f"opened handle is a reparse point: {candidate}")
        final = _final_path_from_fd(fd)
        if final is None:
            # Fall back to the caller's resolved path when the platform cannot
            # name the handle. Still require it to sit under the vault root.
            try:
                final = candidate.resolve(strict=True)
            except OSError as exc:
                raise VaultOpenError(f"cannot resolve opened path: {candidate}") from exc
        else:
            try:
                final = final.resolve(strict=True)
            except OSError as exc:
                raise VaultOpenError(f"cannot resolve final path: {final}") from exc
        if not final.is_relative_to(root):
            raise VaultOpenError(f"opened path escaped vault: {final}")
        if info.st_size > max_bytes:
            raise VaultOpenError(f"file too large: {final}")
        raw = os.read(fd, max_bytes + 1)
        if len(raw) > max_bytes:
            raise VaultOpenError(f"file too large: {final}")
        return raw, info
    finally:
        os.close(fd)


def resolve_vault_file(root: Path, rel: str) -> Path:
    """Map a validated relative path to an absolute path under root."""
    clean = validate_rel_path(rel)
    absolute = (root / Path(*clean.split("/"))).resolve(strict=False)
    if not absolute.is_relative_to(root.resolve(strict=True)):
        raise VaultPathError("path escapes the vault")
    return absolute


_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def validate_rel_path(value: str) -> str:
    """Accept only a relative vault path. Reject traversal, devices, and ADS names."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise VaultPathError("path is empty or too long")
    if "\x00" in value or "%" in value or ":" in value:
        raise VaultPathError("path contains a forbidden character")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/"):
        raise VaultPathError("absolute paths are not allowed")
    parts = normalized.split("/")
    cleaned: list[str] = []
    for part in parts:
        if part in {"", ".", ".."}:
            raise VaultPathError("path is not a normalized relative path")
        if part.upper().split(".", 1)[0] in _RESERVED:
            raise VaultPathError("path uses a reserved device name")
        cleaned.append(unicodedata.normalize("NFC", part))
    return "/".join(cleaned)


def path_key(rel: str) -> str:
    return unicodedata.normalize("NFC", rel).casefold()
