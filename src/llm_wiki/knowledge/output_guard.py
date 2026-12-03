"""Refuse to create index outputs that would modify the vault.

Phase 1 adds an explicit OutputContext, whole-operation preflight, and
post-open identity checks. Resolved paths are not enough: a hard link can
have a path outside the vault and still be the same file as a note inside
it. Junctions and symlinks are reparse points; their final target is checked
as well.

Stable-tree assumption: the tree stays still from preflight through the
later open. Concurrent replacement after preflight returns is outside that
guarantee. Post-open identity narrows the window; it does not close it.

SQLite check-to-connect exception: after a successful pre-connect handle
check the descriptor is closed and sqlite3.connect chooses its own flags.
This module does not add a VFS and does not claim that interval is safe
against an adversarial replacer.
"""

from __future__ import annotations

import ctypes
import enum
import os
import stat
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_ERROR_MORE_DATA = 234
_ERROR_HANDLE_EOF = 38
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_FILE_READ_ATTRIBUTES = 0x0080
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_APPEND_DATA = 0x0004
_FILE_SHARE_ALL = 0x00000007
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000


class SlotKind(enum.Enum):
    """How an output path may be linked and opened."""

    DIRECTORY = "directory"
    DATABASE = "database"
    SIDECAR = "sidecar"
    STATE = "state"
    LOG = "log"
    PROBE = "probe"


def _canonical_vault_root(vault: Path | None) -> Path:
    """Absolute existing directory. Relative paths and links are resolved.

    Direct ``OutputContext(...)`` construction uses this too. A relative
    spelling, a symlink, or a Windows junction is stored only as the final
    directory, so containment checks cannot miss the real vault.
    """
    if vault is None or not isinstance(vault, Path):
        raise ValueError("output context requires a vault root")
    try:
        root = Path(vault).resolve(strict=True)
    except OSError as exc:
        raise ValueError("output context requires an existing vault directory") from exc
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("output context requires an existing vault directory")
    return root


@dataclass(frozen=True)
class OutputContext:
    """Resolved vault root required by every guarded writer."""

    vault_root: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "vault_root", _canonical_vault_root(self.vault_root))

    @classmethod
    def from_vault(cls, vault: Path | None) -> OutputContext:
        return cls(vault_root=_canonical_vault_root(vault))

    def require(self) -> OutputContext:
        return require_context(self)


@dataclass(frozen=True)
class PlannedPath:
    path: Path
    kind: SlotKind


@dataclass(frozen=True)
class PathIdentity:
    """Platform file identity captured at preflight or from an open handle."""

    device: int
    inode: int
    nlink: int
    is_dir: bool
    final_path: Path | None = None


@dataclass
class PreflightEntry:
    planned: PlannedPath
    existed: bool
    identity: PathIdentity | None
    missing_dirs: tuple[Path, ...] = ()
    create_file: bool = False


@dataclass
class PreflightResult:
    context: OutputContext
    entries: dict[str, PreflightEntry] = field(default_factory=dict)

    def get(self, path: Path) -> PreflightEntry:
        key = _norm(path)
        if key not in self.entries:
            raise ValueError("path was not included in preflight")
        return self.entries[key]


def require_context(context: OutputContext | None) -> OutputContext:
    if context is None or not isinstance(context, OutputContext):
        raise ValueError("output context is required")
    canonical = _canonical_vault_root(context.vault_root)
    if os.path.normcase(str(canonical)) != os.path.normcase(str(context.vault_root)):
        raise ValueError("output context vault root is not canonical")
    return context


def canonical_database_path(database: Path) -> Path:
    """Path SQLite will open. Fail closed if it cannot be resolved.

    An existing file is resolved strictly, so a symlink or junction is followed.
    A missing file keeps its name under the nearest existing ancestor, which may
    itself be several directories above a not-yet-created index folder. A broken
    link raises instead of guessing a location.
    """
    try:
        if database.is_symlink() or database.exists():
            return database.resolve(strict=True)
        base, missing = _existing_ancestor(database)
        resolved = base.resolve(strict=True)
        if not resolved.is_dir():
            raise OSError("database ancestor is not a directory")
        for part in reversed(missing):
            resolved = resolved / part
        return resolved
    except OSError as exc:
        raise ValueError("refusing to write an unresolvable database path") from exc


def _existing_ancestor(database: Path) -> tuple[Path, list[str]]:
    cursor = database
    missing: list[str] = []
    while True:
        if _lexists(cursor):
            return cursor, missing
        if cursor.parent == cursor:
            raise OSError("database path has no existing ancestor")
        missing.append(cursor.name)
        cursor = cursor.parent


def derived_output_paths(database: Path) -> tuple[Path, ...]:
    return tuple(item.path for item in index_derived_set(database))


def index_derived_set(database: Path) -> tuple[PlannedPath, ...]:
    """Full index operation preflight set, including rotated logs."""
    canonical = canonical_database_path(database)
    parent = canonical.parent
    state = parent / "state"
    logs = parent / "logs"
    planned: list[PlannedPath] = [
        PlannedPath(canonical, SlotKind.DATABASE),
        PlannedPath(Path(str(canonical) + "-wal"), SlotKind.SIDECAR),
        PlannedPath(Path(str(canonical) + "-shm"), SlotKind.SIDECAR),
        PlannedPath(Path(str(canonical) + "-journal"), SlotKind.SIDECAR),
        PlannedPath(state, SlotKind.DIRECTORY),
        PlannedPath(state / "index-writer.lock", SlotKind.STATE),
        PlannedPath(state / "run-state.json", SlotKind.STATE),
        PlannedPath(state / "run-state.json.tmp", SlotKind.STATE),
        PlannedPath(state / "paused", SlotKind.STATE),
        PlannedPath(state / "unusable", SlotKind.STATE),
        PlannedPath(state / "audit-pending", SlotKind.STATE),
        PlannedPath(logs, SlotKind.DIRECTORY),
        PlannedPath(logs / "auto-index.log", SlotKind.LOG),
    ]
    for index in range(1, 6):
        planned.append(PlannedPath(logs / f"auto-index.log.{index}", SlotKind.LOG))
    supplied = Path(database)
    if _norm(supplied) != _norm(canonical):
        planned.append(PlannedPath(supplied, SlotKind.DATABASE))
        for suffix in ("-wal", "-shm", "-journal"):
            planned.append(PlannedPath(Path(str(supplied) + suffix), SlotKind.SIDECAR))
    return tuple(planned)


def database_connect_set(database: Path, *, writable: bool) -> tuple[PlannedPath, ...]:
    canonical = canonical_database_path(database)
    planned: list[PlannedPath] = [
        PlannedPath(canonical, SlotKind.DATABASE),
        PlannedPath(Path(str(canonical) + "-wal"), SlotKind.SIDECAR),
        PlannedPath(Path(str(canonical) + "-shm"), SlotKind.SIDECAR),
        PlannedPath(Path(str(canonical) + "-journal"), SlotKind.SIDECAR),
        PlannedPath(canonical.parent, SlotKind.DIRECTORY),
    ]
    if writable and not _lexists(canonical.parent):
        # Missing parents are recorded during preflight of the database path.
        pass
    supplied = Path(database)
    if _norm(supplied) != _norm(canonical):
        planned.append(PlannedPath(supplied, SlotKind.DATABASE))
        for suffix in ("-wal", "-shm", "-journal"):
            planned.append(PlannedPath(Path(str(supplied) + suffix), SlotKind.SIDECAR))
    return tuple(planned)


def probe_output_set(directory: Path) -> tuple[PlannedPath, ...]:
    root = Path(directory)
    return (
        PlannedPath(root, SlotKind.DIRECTORY),
        PlannedPath(root / "probe.lock", SlotKind.PROBE),
        PlannedPath(root / "probe.log", SlotKind.PROBE),
    )


def lock_output_set(database: Path) -> tuple[PlannedPath, ...]:
    lock = canonical_database_path(database).parent / "state" / "index-writer.lock"
    return (
        PlannedPath(lock.parent, SlotKind.DIRECTORY),
        PlannedPath(lock, SlotKind.STATE),
    )


def manual_index_set(database: Path) -> tuple[PlannedPath, ...]:
    """Paths the index command can create: lock, state directory, database family.

    Rotated auto-index logs and run-state files are not part of a manual index.
    An unsafe log must not block this operation. The lock, ``state/``, database,
    and sidecars still fail closed.
    """
    ordered: list[PlannedPath] = []
    seen: set[str] = set()
    for item in (*lock_output_set(database), *database_connect_set(database, writable=True)):
        key = _norm(item.path)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return tuple(ordered)


def state_output_set(database: Path) -> tuple[PlannedPath, ...]:
    directory = canonical_database_path(database).parent / "state"
    return (
        PlannedPath(directory, SlotKind.DIRECTORY),
        PlannedPath(directory / "run-state.json", SlotKind.STATE),
        PlannedPath(directory / "run-state.json.tmp", SlotKind.STATE),
        PlannedPath(directory / "paused", SlotKind.STATE),
        PlannedPath(directory / "unusable", SlotKind.STATE),
        PlannedPath(directory / "audit-pending", SlotKind.STATE),
    )


def log_output_set(path: Path) -> tuple[PlannedPath, ...]:
    active = Path(path)
    planned = [
        PlannedPath(active.parent, SlotKind.DIRECTORY),
        PlannedPath(active, SlotKind.LOG),
    ]
    for index in range(1, 6):
        planned.append(PlannedPath(Path(f"{active}.{index}"), SlotKind.LOG))
    return tuple(planned)


def assert_outputs_outside_vault(
    vault: Path, *candidates: Path, database: Path | None = None
) -> None:
    """Raise before any output is created if a path would write vault content."""
    context = OutputContext.from_vault(vault)
    planned: list[PlannedPath] = []
    if database is not None:
        planned.extend(index_derived_set(database))
    for candidate in candidates:
        planned.append(_classify_candidate(Path(candidate)))
    preflight_outputs(context, planned)


def _classify_candidate(path: Path) -> PlannedPath:
    name = path.name.lower()
    if name in {"probe.lock", "probe.log"}:
        return PlannedPath(path, SlotKind.PROBE)
    if name.startswith("auto-index.log"):
        return PlannedPath(path, SlotKind.LOG)
    if name in {
        "index-writer.lock",
        "run-state.json",
        "run-state.json.tmp",
        "paused",
        "unusable",
        "audit-pending",
    }:
        return PlannedPath(path, SlotKind.STATE)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if path.suffix.lower() in {".sqlite", ".db"} or "sqlite" in name:
            return PlannedPath(path, SlotKind.DATABASE)
        return PlannedPath(path, SlotKind.DIRECTORY)
    except OSError as exc:
        raise ValueError("refusing to write inside the vault") from exc
    if stat.S_ISDIR(info.st_mode) and not _is_reparse_lstat(info, path):
        return PlannedPath(path, SlotKind.DIRECTORY)
    if name.endswith(("-wal", "-shm", "-journal")):
        return PlannedPath(path, SlotKind.SIDECAR)
    if path.suffix.lower() in {".sqlite", ".db"} or "sqlite" in name:
        return PlannedPath(path, SlotKind.DATABASE)
    return PlannedPath(path, SlotKind.STATE)


# Canonical strings. Lookup returns these objects, never the caller's value.
_REFUSAL_CANONICAL = {
    "proc-deleted-nlink": "proc-deleted-nlink",
    "proc-resolve-failed": "proc-resolve-failed",
    "unlinked-sidecar-path": "unlinked-sidecar-path",
    "identity-mismatch": "identity-mismatch",
    "nlink": "nlink",
    "other-guard-refusal": "other-guard-refusal",
}
REFUSAL_CODES = frozenset(_REFUSAL_CANONICAL)


def _guard_refusal(code: str, cause: BaseException | None = None) -> None:
    """Raise the usual vault ValueError and attach a fixed branch code.

    The message and exception type stay the same. Callers that do not read
    ``refusal_code`` are unchanged. The code is never taken from exception text.
    """
    if code not in REFUSAL_CODES:
        code = "other-guard-refusal"
    exc = ValueError("refusing to write inside the vault")
    exc.refusal_code = code  # type: ignore[attr-defined]
    if cause is None:
        raise exc
    raise exc from cause


def refusal_code(exc: BaseException) -> str:
    """Canonical allowlisted code, or ``other-guard-refusal``.

    Only a builtin ``str`` is accepted. Subclasses and unhashable values are
    rejected without being stringified. The returned text is the allowlist's
    own string, not the object stored on the exception.

    Attribute access is contained here, including ``SystemExit`` and
    ``KeyboardInterrupt``. This helper only classifies a diagnostic tag. It
    is not on the launcher, indexer, or filesystem-guard path, so a real
    interrupt in those workflows still propagates.
    """
    try:
        code = getattr(exc, "refusal_code", None)
    except BaseException:
        return "other-guard-refusal"
    if type(code) is not str:
        return "other-guard-refusal"
    canonical = _REFUSAL_CANONICAL.get(code)
    if canonical is None:
        return "other-guard-refusal"
    return canonical


def preflight_outputs(
    context: OutputContext | None,
    paths: Sequence[PlannedPath],
    *,
    optional_readonly_sidecars: bool = False,
) -> PreflightResult:
    """Validate every planned output before the caller's first mutation.

    ``optional_readonly_sidecars`` is set only by the read-only index connect.
    It does not apply to writable connects. A sidecar can still change between
    this check and the later SQLite open; this function does not close that race.
    """
    ctx = require_context(context)
    result = PreflightResult(context=ctx)
    for planned in paths:
        entry = _preflight_one(
            ctx, planned, optional_readonly_sidecars=optional_readonly_sidecars
        )
        result.entries[_norm(planned.path)] = entry
    return result


def _preflight_one(
    context: OutputContext,
    planned: PlannedPath,
    *,
    optional_readonly_sidecars: bool = False,
) -> PreflightEntry:
    path = Path(planned.path)
    root = context.vault_root
    try:
        info = path.lstat()
        existed = True
    except FileNotFoundError:
        return _preflight_missing(context, planned)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)

    is_link = _is_reparse_lstat(info, path)
    if planned.kind == SlotKind.DIRECTORY:
        if is_link:
            final = _resolve_final(path)
            if not final.is_dir():
                _guard_refusal("other-guard-refusal")
            if _is_inside(root, final):
                _guard_refusal("other-guard-refusal")
            identity = _identity_from_lstat(info, final_path=final)
            return PreflightEntry(planned=planned, existed=True, identity=identity)
        if not stat.S_ISDIR(info.st_mode):
            _guard_refusal("other-guard-refusal")
        if _is_inside(root, path.resolve(strict=False)):
            _guard_refusal("other-guard-refusal")
        identity = _identity_from_lstat(info, final_path=path.resolve(strict=False))
        return PreflightEntry(planned=planned, existed=True, identity=identity)

    # File slots.
    if is_link:
        if planned.kind in {SlotKind.STATE, SlotKind.LOG, SlotKind.PROBE}:
            # Alias replace semantics are unsafe for these slots.
            _guard_refusal("other-guard-refusal")
        final = _resolve_final(path)
        if not final.is_file():
            _guard_refusal("other-guard-refusal")
        if _is_inside(root, final):
            _guard_refusal("other-guard-refusal")
        _assert_hard_links_outside(root, final)
        identity = _stat_identity(final)
        return PreflightEntry(planned=planned, existed=True, identity=identity)

    if not stat.S_ISREG(info.st_mode):
        _guard_refusal("other-guard-refusal")
    resolved = path.resolve(strict=False)
    if _is_inside(root, resolved):
        _guard_refusal("other-guard-refusal")
    try:
        _assert_hard_links_outside(root, path)
    except FileNotFoundError:
        # The stat itself found no file. A security ValueError is not caught
        # here, so a hard-link refusal cannot be turned into absence by
        # deleting the name afterward. Writable callers do not opt in.
        if optional_readonly_sidecars and planned.kind == SlotKind.SIDECAR:
            return _preflight_missing(context, planned)
        _guard_refusal("other-guard-refusal")
    identity = _identity_from_lstat(info, final_path=resolved)
    return PreflightEntry(planned=planned, existed=True, identity=identity)


def _preflight_missing(context: OutputContext, planned: PlannedPath) -> PreflightEntry:
    path = Path(planned.path)
    root = context.vault_root
    try:
        ancestor, missing = _existing_ancestor(path)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    try:
        info = ancestor.lstat()
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    is_link = _is_reparse_lstat(info, ancestor)
    if is_link:
        final = _resolve_final(ancestor)
        if not final.is_dir() or _is_inside(root, final):
            _guard_refusal("other-guard-refusal")
    else:
        if not stat.S_ISDIR(info.st_mode):
            _guard_refusal("other-guard-refusal")
        final = ancestor.resolve(strict=False)
        if _is_inside(root, final):
            _guard_refusal("other-guard-refusal")
    # ``missing`` is deepest-first. A directory slot creates every missing
    # component including itself; a file slot creates only its parents.
    create_file = planned.kind != SlotKind.DIRECTORY
    components = list(reversed(missing[1:] if create_file else missing))
    missing_dirs: list[Path] = []
    cursor = final
    for part in components:
        cursor = cursor / part
        missing_dirs.append(cursor)
    return PreflightEntry(
        planned=planned,
        existed=False,
        identity=None,
        missing_dirs=tuple(missing_dirs),
        create_file=create_file,
    )


def _assert_hard_links_outside(root: Path, path: Path) -> None:
    if os.name == "nt":
        try:
            info = path.stat()
        except FileNotFoundError:
            return
        except OSError as exc:
            _guard_refusal("other-guard-refusal", exc)
        if _is_inside(root, path):
            _guard_refusal("other-guard-refusal")
        if info.st_nlink <= 1:
            return
        for name in _hard_link_names(path):
            if _is_inside(root, name) or _is_inside(root, name.resolve(strict=False)):
                _guard_refusal("nlink")
        return
    # Linux: any extra hard link fails closed. FileNotFoundError stays a
    # missing-file signal. Security refusals stay ValueError.
    try:
        info = path.stat()
    except FileNotFoundError:
        raise
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    if not stat.S_ISREG(info.st_mode):
        _guard_refusal("other-guard-refusal")
    if info.st_nlink != 1:
        _guard_refusal("nlink")
    if _is_inside(root, path.resolve(strict=False)):
        _guard_refusal("other-guard-refusal")


def _open_existing_shared(path: Path, *, access: str, flags: int) -> int:
    """Open an existing path without truncation, allowing concurrent share access."""
    if os.name != "nt":
        return os.open(path, flags)
    import msvcrt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    binary = getattr(os, "O_BINARY", 0)
    if access == "readonly":
        desired = _GENERIC_READ
        posix = os.O_RDONLY | binary
    elif access == "append":
        desired = _GENERIC_WRITE
        posix = os.O_WRONLY | os.O_APPEND | binary
    else:
        desired = _GENERIC_READ | _GENERIC_WRITE
        posix = os.O_RDWR | binary
    handle = create_file(
        os.fspath(path),
        desired,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == _INVALID_HANDLE or not handle:
        raise OSError(ctypes.get_last_error(), "CreateFileW failed", os.fspath(path))
    try:
        return msvcrt.open_osfhandle(int(handle), posix)
    except OSError:
        kernel32.CloseHandle(handle)
        raise


def open_checked(
    context: OutputContext | None,
    path: Path,
    *,
    access: str,
    preflight: PreflightResult | None = None,
    create: bool = False,
    planned_kind: SlotKind | None = None,
) -> int:
    """Open a path without truncating, then validate the opened handle.

    access:
      - "rwlock": O_RDWR (existing) or O_RDWR|O_CREAT|O_EXCL (create)
      - "append": O_WRONLY|O_APPEND (existing) or with O_CREAT|O_EXCL (create)
      - "readonly": O_RDONLY only; never creates
    """
    ctx = require_context(context)
    target = Path(path)
    if access not in {"rwlock", "append", "readonly"}:
        raise ValueError("unsupported open access mode")
    if access == "readonly" and create:
        raise ValueError("readonly open cannot create")

    expected: PathIdentity | None = None
    if preflight is not None:
        try:
            entry = preflight.get(target)
        except ValueError:
            entry = None
        else:
            expected = entry.identity
            if entry.existed and create:
                create = False
            if not entry.existed and not create and access != "readonly":
                create = entry.create_file

    if create:
        binary = getattr(os, "O_BINARY", 0)
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | binary
        if access == "append":
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | binary
        fd = os.open(target, flags, 0o600)
        try:
            _fire("open_checked.post_open", path=target, fd=fd, access=access, created=True)
            identity = _identity_from_fd(fd, intended=target, context=ctx, kind=planned_kind)
            if identity.nlink != 1 and os.name != "nt":
                _guard_refusal("nlink")
            if _is_inside(ctx.vault_root, identity.final_path or target):
                _guard_refusal("other-guard-refusal")
            _assert_final_matches(target, identity.final_path)
        except Exception:
            os.close(fd)
            # Empty O_EXCL file may remain when identity cannot prove safety.
            raise
        return fd

    if access == "readonly":
        flags = os.O_RDONLY
    elif access == "append":
        flags = os.O_WRONLY | os.O_APPEND
    else:
        flags = os.O_RDWR
    # Never O_TRUNC. On Windows use a share-compatible open so a concurrent
    # SQLite reader or writer does not turn validation into a false refusal.
    fd = _open_existing_shared(target, access=access, flags=flags)
    try:
        _fire("open_checked.post_open", path=target, fd=fd, access=access, created=False)
        identity = _identity_from_fd(fd, intended=target, context=ctx, kind=planned_kind)
        if expected is not None and not _same_identity(expected, identity):
            _guard_refusal("identity-mismatch")
        unlinked_readonly_sidecar = _is_unlinked_readonly_sidecar(
            access=access,
            kind=planned_kind,
            intended=target,
            identity=identity,
        )
        if os.name != "nt" and not identity.is_dir and identity.nlink != 1:
            if not unlinked_readonly_sidecar:
                if identity.nlink == 0 and planned_kind == SlotKind.SIDECAR:
                    _guard_refusal("unlinked-sidecar-path")
                _guard_refusal("nlink")
        final = identity.final_path or target
        if _is_inside(ctx.vault_root, final):
            _guard_refusal("other-guard-refusal")
        # A read-only sidecar may be replaced by SQLite between the open and
        # the final-path query. The handle must still be outside the vault.
        # Writers and the database file itself keep the exact-path match.
        if not (access == "readonly" and planned_kind == SlotKind.SIDECAR):
            _assert_final_matches(target, identity.final_path)
        elif unlinked_readonly_sidecar:
            _assert_final_matches(target, identity.final_path)
        if not identity.is_dir and not unlinked_readonly_sidecar:
            # A deleted NTFS file's final path can be under \$Extend\$Deleted,
            # and probing it raises PermissionError. Fall back to the planned
            # path, which is the directory entry this open was asked to check.
            # An unlinked read-only sidecar has link count 0, so it has no
            # remaining name to list.
            _assert_hard_links_outside(
                ctx.vault_root, final if _path_exists(final) else target
            )
    except Exception:
        os.close(fd)
        raise
    return fd


def validate_fd(
    context: OutputContext | None,
    fd: int,
    *,
    intended: Path,
    expected: PathIdentity | None = None,
) -> PathIdentity:
    """Re-check an already-open descriptor before a payload write."""
    ctx = require_context(context)
    _fire("validate_fd", path=Path(intended), fd=fd)
    identity = _identity_from_fd(fd, intended=intended, context=ctx, kind=None)
    if expected is not None and not _same_identity(expected, identity):
        _guard_refusal("identity-mismatch")
    if os.name != "nt" and not identity.is_dir and identity.nlink != 1:
        _guard_refusal("nlink")
    final = identity.final_path or intended
    if _is_inside(ctx.vault_root, final):
        _guard_refusal("other-guard-refusal")
    _assert_final_matches(Path(intended), identity.final_path)
    if os.name == "nt" and not identity.is_dir:
        _assert_hard_links_outside(ctx.vault_root, final)
    return identity


def _assert_final_matches(intended: Path, final: Path | None) -> None:
    """The handle must name the planned path (after following verified aliases)."""
    if final is None:
        _guard_refusal("other-guard-refusal")
    try:
        planned = Path(intended).resolve(strict=False)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    if _norm(planned) != _norm(final):
        _guard_refusal("other-guard-refusal")


def ensure_directory(
    context: OutputContext | None,
    path: Path,
    *,
    preflight: PreflightResult | None = None,
) -> None:
    """Create a missing directory only after preflight accepted it."""
    ctx = require_context(context)
    target = Path(path)
    if preflight is not None:
        entry = preflight.get(target)
        if entry.planned.kind != SlotKind.DIRECTORY:
            raise ValueError("refusing to write inside the vault")
        if target.exists():
            return
        for missing in entry.missing_dirs:
            if not missing.exists():
                os.mkdir(missing)
        if not target.exists():
            os.mkdir(target)
        return
    if target.exists():
        preflight_outputs(ctx, (PlannedPath(target, SlotKind.DIRECTORY),))
        return
    # Self-check path: preflight then create.
    result = preflight_outputs(ctx, (PlannedPath(target, SlotKind.DIRECTORY),))
    entry = result.get(target)
    for missing in entry.missing_dirs:
        if not missing.exists():
            os.mkdir(missing)
    if not target.exists():
        os.mkdir(target)


def _identity_from_fd(
    fd: int,
    *,
    intended: Path,
    context: OutputContext,
    kind: SlotKind | None,
) -> PathIdentity:
    if os.name == "nt":
        return _windows_identity_from_fd(fd, intended=intended)
    return _linux_identity_from_fd(fd, intended=intended)


# Kernel suffix on /proc/self/fd/N after the opened directory entry is unlinked.
_PROC_DELETED_SUFFIX = " (deleted)"


def _linux_identity_from_fd(fd: int, *, intended: Path) -> PathIdentity:
    try:
        info = os.fstat(fd)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    if stat.S_ISLNK(info.st_mode):
        _guard_refusal("other-guard-refusal")
    proc = _proc_fd_path(fd)
    try:
        raw = os.readlink(proc)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)
    deleted = raw.endswith(_PROC_DELETED_SUFFIX)
    if deleted:
        # Link count 0 plus this exact suffix is an unlinked inode. Any other
        # link count with that suffix is ambiguous and fails closed.
        if info.st_nlink != 0 or stat.S_ISDIR(info.st_mode):
            _guard_refusal("proc-deleted-nlink")
        original = raw[: -len(_PROC_DELETED_SUFFIX)]
        if not original or original.endswith(_PROC_DELETED_SUFFIX):
            _guard_refusal("proc-deleted-nlink")
        try:
            final = Path(original).resolve(strict=False)
        except OSError as exc:
            _guard_refusal("proc-deleted-nlink", exc)
        if not final.is_absolute():
            _guard_refusal("proc-deleted-nlink")
    else:
        # The link text was a live path. Strict resolution can still fail if
        # that entry disappears before it is resolved. This code is only that
        # branch. readlink failure and the deleted-suffix checks stay separate.
        try:
            final = Path(raw).resolve(strict=True)
        except OSError as exc:
            _guard_refusal("proc-resolve-failed", exc)
    return PathIdentity(
        device=info.st_dev,
        inode=info.st_ino,
        nlink=info.st_nlink,
        is_dir=stat.S_ISDIR(info.st_mode),
        final_path=final,
    )


def _paths_same(left: Path, right: Path) -> bool:
    try:
        planned = Path(left).resolve(strict=False)
        actual = Path(right).resolve(strict=False)
    except OSError:
        return False
    return _norm(planned) == _norm(actual)


def _is_unlinked_readonly_sidecar(
    *,
    access: str,
    kind: SlotKind | None,
    intended: Path,
    identity: PathIdentity,
) -> bool:
    """True only for a read-only SQLite sidecar whose last name was unlinked.

    Link count 0 is not a second hard link. The ``/proc`` text is not
    provenance by itself: the recovered path must equal the approved sidecar.
    Link count above 1 is never this case. The main database, logs, state
    files, and writable sidecars are not this case.
    """
    if os.name == "nt" or identity.is_dir or identity.nlink != 0:
        return False
    if access != "readonly" or kind != SlotKind.SIDECAR:
        return False
    if identity.final_path is None:
        return False
    if not intended.name.endswith(("-wal", "-shm", "-journal")):
        return False
    return _paths_same(intended, identity.final_path)


def _proc_fd_path(fd: int) -> Path:
    return Path(f"/proc/self/fd/{fd}")


class _ByHandleFileInformation(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


def _win_file_information(handle: int) -> tuple[int, int, int, bool]:
    """(volume serial, file index, link count, is_dir) from GetFileInformationByHandle."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_file_info = kernel32.GetFileInformationByHandle
    get_file_info.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    get_file_info.restype = wintypes.BOOL
    info = _ByHandleFileInformation()
    if not get_file_info(handle, ctypes.byref(info)):
        raise ValueError("refusing to write inside the vault")
    return (
        int(info.dwVolumeSerialNumber),
        (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow),
        int(info.nNumberOfLinks),
        bool(info.dwFileAttributes & 0x10),
    )


def _win_final_path(handle: int) -> Path:
    """Final DOS path of the opened handle from GetFinalPathNameByHandleW."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_final_path = kernel32.GetFinalPathNameByHandleW
    get_final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_final_path.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = get_final_path(handle, buffer, len(buffer), 0)
    if length == 0 or length >= len(buffer):
        raise ValueError("refusing to write inside the vault")
    raw = buffer.value
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(raw)


def _windows_identity_from_fd(fd: int, *, intended: Path) -> PathIdentity:
    try:
        handle = msvcrt_get_osfhandle(fd)
    except OSError as exc:
        raise ValueError("refusing to write inside the vault") from exc
    device, inode, nlink, is_dir = _win_file_information(handle)
    final = _win_final_path(handle)
    if not is_dir and nlink > 1:
        # Extra names exist. They must be listed or the open fails closed.
        # A link count of 0 or 1 has no second name. SQLite can unlink a
        # sidecar while this handle is still open; listing that missing
        # entry is not required. Callers still reject a final path inside
        # the vault.
        _hard_link_names(final)
    return PathIdentity(
        device=device,
        inode=inode,
        nlink=nlink,
        is_dir=is_dir,
        final_path=final,
    )


def msvcrt_get_osfhandle(fd: int) -> int:
    import msvcrt

    return msvcrt.get_osfhandle(fd)


def _stat_identity(path: Path) -> PathIdentity:
    info = path.stat()
    return PathIdentity(
        device=info.st_dev,
        inode=info.st_ino,
        nlink=info.st_nlink,
        is_dir=stat.S_ISDIR(info.st_mode),
        final_path=path.resolve(strict=False),
    )


def _identity_from_lstat(info: os.stat_result, *, final_path: Path | None) -> PathIdentity:
    return PathIdentity(
        device=info.st_dev,
        inode=info.st_ino,
        nlink=info.st_nlink,
        is_dir=stat.S_ISDIR(info.st_mode),
        final_path=final_path,
    )


def identity_key(identity: PathIdentity) -> tuple[int, int]:
    """Comparable (device, file index) for lstat- and handle-derived identities.

    On Windows, ``os.lstat`` may report the 64-bit volume serial from
    FILE_ID_INFO while GetFileInformationByHandle reports its low 32 bits.
    """
    device = identity.device
    if os.name == "nt":
        device &= 0xFFFFFFFF
    return device, identity.inode


def _same_identity(left: PathIdentity, right: PathIdentity) -> bool:
    return identity_key(left) == identity_key(right)


def _resolve_final(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        _guard_refusal("other-guard-refusal", exc)


def _lexists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ValueError("refusing to write inside the vault") from exc


def _is_reparse_lstat(info: os.stat_result, path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    attributes = getattr(info, "st_file_attributes", 0) or 0
    return bool(attributes & _REPARSE_POINT)


def _path_exists(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return path.exists()
    except OSError:
        return False


def _canonical_key(path: Path) -> str:
    """Case-folded absolute path after resolving links that already exist."""
    try:
        resolved = Path(path).resolve(strict=False)
    except OSError as exc:
        raise ValueError("refusing to write inside the vault") from exc
    return os.path.normcase(os.path.abspath(str(resolved)))


def _is_inside(root: Path, candidate: Path) -> bool:
    root_key = _canonical_key(root)
    cand_key = _canonical_key(candidate)
    if cand_key == root_key:
        return True
    prefix = root_key.rstrip("\\/") + os.sep
    return cand_key.startswith(prefix)


def _norm(path: Path) -> str:
    return os.path.normcase(str(Path(path)))


def _hard_link_names(path: Path) -> list[Path]:
    """Every directory entry for this file. Fail closed if they cannot be listed."""
    if os.name != "nt":
        return [path.resolve(strict=False)]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    find_first = kernel32.FindFirstFileNameW
    find_first.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
    ]
    find_first.restype = wintypes.HANDLE
    find_next = kernel32.FindNextFileNameW
    find_next.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR]
    find_next.restype = wintypes.BOOL
    find_close = kernel32.FindClose
    find_close.argtypes = [wintypes.HANDLE]
    find_close.restype = wintypes.BOOL

    buffer_len = 4096
    buffer = ctypes.create_unicode_buffer(buffer_len)
    size = wintypes.DWORD(buffer_len)
    handle = find_first(os.fspath(path), 0, ctypes.byref(size), buffer)
    if handle == _INVALID_HANDLE or not handle:
        raise ValueError("refusing to write inside the vault")
    names: list[Path] = []
    try:
        while True:
            names.append(_qualify(path, buffer.value))
            size = wintypes.DWORD(buffer_len)
            if find_next(handle, ctypes.byref(size), buffer):
                continue
            error = ctypes.get_last_error()
            if error in {_ERROR_HANDLE_EOF, 18}:
                break
            if error == _ERROR_MORE_DATA:
                buffer_len = max(int(size.value), buffer_len * 2)
                buffer = ctypes.create_unicode_buffer(buffer_len)
                continue
            raise ValueError("refusing to write inside the vault")
    finally:
        find_close(handle)
    if not names:
        raise ValueError("refusing to write inside the vault")
    return names


def _qualify(path: Path, link_name: str) -> Path:
    if link_name.startswith("\\\\"):
        return Path(link_name)
    drive = path.drive
    if not link_name.startswith("\\"):
        link_name = "\\" + link_name
    return Path(f"{drive}{link_name}")


# Failure-injection seams for tests. A hook is a callable that receives keyword
# arguments and may raise; an exception is handled exactly like a failed check.
# Keys used by this package:
#   open_checked.post_open        after os.open, before handle validation
#   validate_fd                   before every descriptor re-check
#   checked_log.before_unlink     before unlinking auto-index.log.5
#   checked_log.before_replace    before each rotation os.replace
#   checked_log.before_write      before an append to the active log
_test_hooks: dict[str, object] = {}


def _hook(name: str) -> object | None:
    return _test_hooks.get(name)


def _fire(name: str, **kwargs: object) -> None:
    hook = _test_hooks.get(name)
    if callable(hook):
        hook(**kwargs)
