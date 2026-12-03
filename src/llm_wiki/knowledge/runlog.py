"""Checked rotating log of allowlisted fields. Free text is rejected.

RotatingFileHandler is not used. Rotation is not atomic: a failure after the
first successful unlink or rename can leave a partial backup chain. The next
append targets only a freshly validated active descriptor. Until that
descriptor is obtained, emit fails closed and writes nothing.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from llm_wiki.knowledge.output_guard import (
    OutputContext,
    PathIdentity,
    PlannedPath,
    SlotKind,
    _fire,
    ensure_directory,
    open_checked,
    preflight_outputs,
    require_context,
    validate_fd,
)

_RUN_ID = re.compile(r"[0-9a-f]{8}")
_IDENT = re.compile(r"[A-Za-z0-9_.]{0,80}")
_EVENTS = frozenset({"run_end", "skip", "interrupted", "unusable"})
_MODES = frozenset({"fast", "full", "none"})
_TRIGGERS = frozenset({"scheduled", "manual", "force", "none"})
_OUTCOMES = frozenset({"success", "degraded", "failed", "environment", "skipped", "none"})
_ERRORS = frozenset(
    {
        "none",
        "scan_incomplete",
        "read_error",
        "database_locked",
        "integrity",
        "vault_unavailable",
        "fts_capability",
        "config",
        "interrupted",
        "unusable",
        "unexpected",
        "malformed",
        "paused",
        "cooldown",
        "backoff",
        "busy",
    }
)
_EXC_TYPES = frozenset(
    {
        "none",
        "OperationalError",
        "DatabaseError",
        "IntegrityError",
        "IndexIntegrityError",
        "FtsCapabilityError",
        "OSError",
        "FileNotFoundError",
        "NotADirectoryError",
        "PermissionError",
        "TimeoutError",
        "ValueError",
        "TypeError",
        "other",
    }
)

MAX_BYTES = 512 * 1024
_BACKUP_COUNT = 5
_TAIL_WINDOW = 8192
_STAMP_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_COUNT_TEXT = re.compile(r"\d{1,10}")
_RECORD_FIELDS = (
    ("ts", "stamp"),
    ("event", "event"),
    ("run_id", "run_id"),
    ("mode", "mode"),
    ("trigger", "trigger"),
    ("outcome", "outcome"),
    ("error_code", "error"),
    ("exc_type", "exc"),
    ("os_errno", "count"),
    ("winerror", "count"),
    ("exit_code", "count"),
    ("duration_ms", "count"),
    ("documents", "count"),
    ("updated", "count"),
    ("removed", "count"),
    ("renamed", "count"),
    ("skipped", "count"),
    ("scan_failures", "count"),
    ("read_errors", "count"),
    ("stale", "count"),
    ("consecutive_failures", "count"),
    ("module", "ident"),
    ("function", "ident"),
    ("line", "count"),
)


def exc_type_name(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if name in _EXC_TYPES else "other"


def exc_numbers(exc: BaseException) -> tuple[int, int]:
    errno = getattr(exc, "errno", 0)
    winerror = getattr(exc, "winerror", 0)
    if isinstance(errno, bool) or not isinstance(errno, int):
        errno = 0
    if isinstance(winerror, bool) or not isinstance(winerror, int):
        winerror = 0
    return errno, winerror


def code_site(exc: BaseException) -> tuple[str, str, int]:
    """Module, function, and line inside this package. Never a filesystem path."""
    module = ""
    function = ""
    line = 0
    traceback = exc.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        name = frame.f_globals.get("__name__", "")
        if isinstance(name, str) and name.startswith("llm_wiki.knowledge"):
            short = name.removeprefix("llm_wiki.knowledge.")
            if _IDENT.fullmatch(short):
                module = short
            func = frame.f_code.co_name
            if isinstance(func, str) and _IDENT.fullmatch(func):
                function = func
            line = traceback.tb_lineno if isinstance(traceback.tb_lineno, int) else 0
        traceback = traceback.tb_next
    return module, function, line


def _append_record(fd: int, payload: bytes) -> None:
    """Accept every byte of one record. This does not fsync or truncate.

    A short positive write continues at the unwritten tail. InterruptedError
    retries that same tail. A zero-byte write or any other OSError fails
    immediately. The attempt budget stops a retry loop; it is not durability.
    """
    view = memoryview(payload)
    offset = 0
    attempts = 0
    limit = max(len(payload), 1) + 8
    while offset < len(view):
        try:
            written = os.write(fd, bytes(view[offset:]))
        except InterruptedError:
            attempts += 1
            if attempts > limit:
                raise OSError("incomplete audit record") from None
            continue
        attempts += 1
        if isinstance(written, bool) or not isinstance(written, int) or written <= 0:
            raise OSError("incomplete audit record")
        if written > len(view) - offset or attempts > limit:
            raise OSError("incomplete audit record")
        offset += written


def _record_line_text(line: str) -> str | None:
    """Return text for the strict validator.

    A legacy CRLF record is the characters before LF with exactly one CR as
    the last character. That one CR is dropped. Any other CR is refused.
    This does not strip, rstrip, or replace embedded CR bytes.
    """
    if "\r" not in line:
        return line
    if not line.endswith("\r"):
        return None
    without_terminal_cr = line[:-1]
    if "\r" in without_terminal_cr:
        return None
    return without_terminal_cr


def _accepted_record_line(line: str) -> str | None:
    """Strict 24-field text, or None when the line is not an accepted record."""
    candidate = _record_line_text(line)
    if candidate is None or not _valid_record_line(candidate):
        return None
    return candidate


def _valid_record_line(line: str) -> bool:
    """True only for one complete allowlisted record. A prefix is not enough."""
    parts = line.split(" ")
    if len(parts) != len(_RECORD_FIELDS) or any(part == "" for part in parts):
        return False
    for token, (key, kind) in zip(parts, _RECORD_FIELDS, strict=True):
        prefix = key + "="
        if not token.startswith(prefix):
            return False
        value = token[len(prefix) :]
        if kind == "stamp" and _STAMP_TEXT.fullmatch(value) is None:
            return False
        if kind == "event" and value not in _EVENTS:
            return False
        if kind == "run_id" and _RUN_ID.fullmatch(value) is None:
            return False
        if kind == "mode" and value not in _MODES:
            return False
        if kind == "trigger" and value not in _TRIGGERS:
            return False
        if kind == "outcome" and value not in _OUTCOMES:
            return False
        if kind == "error" and value not in _ERRORS:
            return False
        if kind == "exc" and value not in _EXC_TYPES:
            return False
        if kind == "ident" and value != "-" and _IDENT.fullmatch(value) is None:
            return False
        if kind == "count":
            if _COUNT_TEXT.fullmatch(value) is None or int(value) > 1_000_000_000:
                return False
    return True


def _tail_bytes_allow_append(data: bytes, *, entire_file: bool = True) -> bool:
    """A missing newline or a last line that is not a full record refuses append.

    When ``data`` is only the tail window, the final record is accepted only
    if a preceding LF inside that window shows where the record begins.
    """
    if not data.endswith(b"\n"):
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return False
    lines = text.split("\n")
    if len(lines) < 2 or lines[-1] != "":
        return False
    if not entire_file and len(lines) < 3:
        return False
    return _accepted_record_line(lines[-2]) is not None


def _blob_has_record(blob: bytes, event: str, run_id: str) -> bool:
    """Match only a fully validated line. The incomplete tail is ignored."""
    if not blob or b"\n" not in blob:
        return False
    complete = blob if blob.endswith(b"\n") else blob[: blob.rfind(b"\n") + 1]
    try:
        text = complete.decode("utf-8")
    except UnicodeError:
        return False
    event_token = f"event={event}"
    run_token = f"run_id={run_id}"
    for line in text.split("\n"):
        if not line:
            continue
        candidate = _accepted_record_line(line)
        if candidate is None:
            continue
        tokens = set(candidate.split(" "))
        if event_token in tokens and run_token in tokens:
            return True
    return False


def _read_fd(fd: int, limit: int) -> bytes:
    size = os.fstat(fd).st_size
    if size < 0 or size > limit:
        raise OSError("audit log tail cannot be read")
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        block = os.read(fd, min(65536, remaining))
        if block == b"":
            raise OSError("audit log tail cannot be read")
        chunks.append(block)
        remaining -= len(block)
    return b"".join(chunks)


def _count(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("log counts must be integers")
    if value < 0 or value > 1_000_000_000:
        raise ValueError("log count is out of range")
    return value


@dataclass(frozen=True)
class LogEvent:
    event: str
    run_id: str
    mode: str = "none"
    trigger: str = "none"
    outcome: str = "none"
    error_code: str = "none"
    exc_type: str = "none"
    os_errno: int = 0
    winerror: int = 0
    exit_code: int = 0
    duration_ms: int = 0
    documents: int = 0
    updated: int = 0
    removed: int = 0
    renamed: int = 0
    skipped: int = 0
    scan_failures: int = 0
    read_errors: int = 0
    stale: int = 0
    consecutive_failures: int = 0
    module: str = ""
    function: str = ""
    line: int = 0

    def __post_init__(self) -> None:
        if self.event not in _EVENTS:
            raise ValueError("event is not allowlisted")
        if _RUN_ID.fullmatch(self.run_id) is None:
            raise ValueError("run_id is not allowlisted")
        if self.mode not in _MODES or self.trigger not in _TRIGGERS:
            raise ValueError("mode or trigger is not allowlisted")
        if self.outcome not in _OUTCOMES or self.error_code not in _ERRORS:
            raise ValueError("outcome or error_code is not allowlisted")
        if self.exc_type not in _EXC_TYPES:
            raise ValueError("exc_type is not allowlisted")
        if not _IDENT.fullmatch(self.module) or not _IDENT.fullmatch(self.function):
            raise ValueError("code site is not allowlisted")
        for name in (
            "os_errno",
            "winerror",
            "exit_code",
            "duration_ms",
            "documents",
            "updated",
            "removed",
            "renamed",
            "skipped",
            "scan_failures",
            "read_errors",
            "stale",
            "consecutive_failures",
            "line",
        ):
            object.__setattr__(self, name, _count(getattr(self, name)))

    def render(self, moment: datetime | None = None) -> str:
        stamp = (moment or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        fields = (
            ("ts", stamp),
            ("event", self.event),
            ("run_id", self.run_id),
            ("mode", self.mode),
            ("trigger", self.trigger),
            ("outcome", self.outcome),
            ("error_code", self.error_code),
            ("exc_type", self.exc_type),
            ("os_errno", str(self.os_errno)),
            ("winerror", str(self.winerror)),
            ("exit_code", str(self.exit_code)),
            ("duration_ms", str(self.duration_ms)),
            ("documents", str(self.documents)),
            ("updated", str(self.updated)),
            ("removed", str(self.removed)),
            ("renamed", str(self.renamed)),
            ("skipped", str(self.skipped)),
            ("scan_failures", str(self.scan_failures)),
            ("read_errors", str(self.read_errors)),
            ("stale", str(self.stale)),
            ("consecutive_failures", str(self.consecutive_failures)),
            ("module", self.module or "-"),
            ("function", self.function or "-"),
            ("line", str(self.line)),
        )
        return " ".join(f"{key}={value}" for key, value in fields)


class CheckedLog:
    """Append-only allowlisted log with checked rotation. Not atomic under failure."""

    def __init__(self, path: Path, context: OutputContext) -> None:
        self.context = require_context(context)
        self.path = Path(path)
        self._fd: int | None = None
        self._identity: PathIdentity | None = None
        self._unusable = False
        # Constructor preflight/open failures raise; later emit failures fail closed.
        preflight_outputs(self.context, self._log_paths())
        if not self._open_active(create_ok=True):
            raise ValueError("refusing to write inside the vault")

    def _log_paths(self) -> tuple[PlannedPath, ...]:
        planned = [
            PlannedPath(self.path.parent, SlotKind.DIRECTORY),
            PlannedPath(self.path, SlotKind.LOG),
        ]
        for index in range(1, _BACKUP_COUNT + 1):
            planned.append(PlannedPath(Path(f"{self.path}.{index}"), SlotKind.LOG))
        return tuple(planned)

    def _close_active(self) -> None:
        fd = self._fd
        self._fd = None
        self._identity = None
        if fd is not None:
            try:
                os.fsync(fd)
            except OSError:
                pass
            os.close(fd)

    def _open_active(
        self, *, create_ok: bool, expected: PathIdentity | None = None
    ) -> bool:
        try:
            preflight = preflight_outputs(self.context, self._log_paths())
            ensure_directory(self.context, self.path.parent, preflight=preflight)
            create = create_ok and not self.path.exists()
            fd = open_checked(
                self.context,
                self.path,
                access="append",
                preflight=preflight,
                create=create,
                planned_kind=SlotKind.LOG,
            )
        except (OSError, ValueError):
            self._fd = None
            self._identity = None
            self._unusable = True
            return False
        try:
            identity = validate_fd(
                self.context, fd, intended=self.path, expected=expected
            )
        except (OSError, ValueError):
            os.close(fd)
            self._fd = None
            self._identity = None
            self._unusable = True
            return False
        self._fd = fd
        self._identity = identity
        self._unusable = False
        return True

    def emit(self, event: LogEvent) -> bool:
        """Append one record, or return False. Audit errors do not escape."""
        try:
            return self._emit_record(event)
        except Exception:
            self._close_active()
            self._unusable = True
            return False

    def _emit_record(self, event: LogEvent) -> bool:
        line = (event.render() + "\n").encode("utf-8")
        if self._unusable:
            # After a failed post-rotation open, refuse any existing active
            # path (it may be a hard link to a backup). Only a brand-new
            # O_EXCL create can clear the fail-closed state.
            if self.path.exists() or not self._open_active(create_ok=True):
                return False
        elif self._fd is None or self._identity is None:
            if not self._open_active(create_ok=True):
                return False
        assert self._fd is not None and self._identity is not None
        try:
            _fire("checked_log.before_write", path=self.path, fd=self._fd)
            validate_fd(
                self.context, self._fd, intended=self.path, expected=self._identity
            )
        except (OSError, ValueError):
            self._close_active()
            self._unusable = True
            return False
        if not self._tail_allows_append():
            # Leave the bytes in place. Do not rotate or append after them.
            self._close_active()
            self._unusable = True
            return False
        size = os.fstat(self._fd).st_size
        if size + len(line) > MAX_BYTES and size > 0:
            if not self._rotate():
                return False
            if self._fd is None or self._identity is None:
                return False
            try:
                validate_fd(
                    self.context, self._fd, intended=self.path, expected=self._identity
                )
            except (OSError, ValueError):
                self._close_active()
                self._unusable = True
                return False
        try:
            _append_record(self._fd, line)
        except OSError:
            # The accepted prefix stays. Truncating could remove an earlier
            # complete record, and rewriting the whole line would duplicate it.
            # This object fails closed so it does not append again.
            self._close_active()
            self._unusable = True
            return False
        return True

    def _rotate(self) -> bool:
        """Rotate backups. Returns False when emit must fail closed.

        The first successful unlink of ``.5`` or rename is the recovery
        boundary. Failure before that reopens the original active inode.
        Failure after that leaves any partial chain and requires a new safe
        active descriptor before the next append.
        """
        prior_identity = self._identity
        try:
            preflight_outputs(self.context, self._log_paths())
        except (OSError, ValueError):
            # Stay on the original descriptor if still valid.
            return self._fd is not None and self._identity is not None

        self._close_active()

        try:
            preflight_outputs(self.context, self._log_paths())
        except (OSError, ValueError):
            return self._open_active(create_ok=False, expected=prior_identity)

        mutated = False
        try:
            oldest = Path(f"{self.path}.{_BACKUP_COUNT}")
            if oldest.exists():
                fd = open_checked(
                    self.context,
                    oldest,
                    access="readonly",
                    create=False,
                    planned_kind=SlotKind.LOG,
                )
                try:
                    validate_fd(self.context, fd, intended=oldest)
                finally:
                    os.close(fd)
                _fire("checked_log.before_unlink", path=oldest)
                oldest.unlink()
                mutated = True

            for index in range(_BACKUP_COUNT - 1, 0, -1):
                source = Path(f"{self.path}.{index}")
                destination = Path(f"{self.path}.{index + 1}")
                if source.exists() and not destination.exists():
                    fd = open_checked(
                        self.context,
                        source,
                        access="rwlock",
                        create=False,
                        planned_kind=SlotKind.LOG,
                    )
                    try:
                        validate_fd(self.context, fd, intended=source)
                    finally:
                        os.close(fd)
                    _fire(
                        "checked_log.before_replace",
                        source=source,
                        target=destination,
                    )
                    os.replace(source, destination)
                    mutated = True

            if self.path.exists():
                fd = open_checked(
                    self.context,
                    self.path,
                    access="rwlock",
                    create=False,
                    planned_kind=SlotKind.LOG,
                )
                try:
                    validate_fd(self.context, fd, intended=self.path)
                finally:
                    os.close(fd)
                destination = Path(f"{self.path}.1")
                _fire(
                    "checked_log.before_replace",
                    source=self.path,
                    target=destination,
                )
                os.replace(self.path, destination)
                mutated = True
        except (OSError, ValueError, RuntimeError):
            if not mutated:
                return self._open_active(create_ok=False, expected=prior_identity)
            # Partial chain remains. Need a new safe active descriptor.
            return self._open_active(create_ok=True)

        return self._open_active(create_ok=True)

    def accepts_append(self) -> bool:
        """False when the active tail is incomplete or cannot be inspected."""
        try:
            return self._tail_allows_append()
        except OSError:
            return False

    def has_complete_record(self, event: str, run_id: str) -> bool | None:
        """True when a validated line exists. None when a log file cannot be read."""
        try:
            if self._fd is None or not self._identity:
                return None
            validate_fd(self.context, self._fd, intended=self.path, expected=self._identity)
            active = self._read_active_bytes(MAX_BYTES + _TAIL_WINDOW)
            if _blob_has_record(active, event, run_id):
                return True
            for index in range(1, _BACKUP_COUNT + 1):
                backup = Path(f"{self.path}.{index}")
                if not backup.exists():
                    continue
                blob = self._read_backup(backup)
                if blob is None:
                    return None
                if _blob_has_record(blob, event, run_id):
                    return True
            return False
        except (OSError, ValueError):
            return None

    def _tail_allows_append(self) -> bool:
        data = self._read_active_bytes(MAX_BYTES + _TAIL_WINDOW)
        if data == b"":
            return True
        window = data[-min(len(data), _TAIL_WINDOW) :]
        return _tail_bytes_allow_append(window, entire_file=len(data) <= _TAIL_WINDOW)

    def _read_active_bytes(self, limit: int) -> bytes:
        """Read the same inode the append descriptor will write. Append stays write-only."""
        if self._fd is None or self._identity is None:
            raise OSError("audit log tail cannot be read")
        validate_fd(self.context, self._fd, intended=self.path, expected=self._identity)
        fd = open_checked(
            self.context,
            self.path,
            access="readonly",
            create=False,
            planned_kind=SlotKind.LOG,
        )
        try:
            identity = validate_fd(self.context, fd, intended=self.path)
            if identity.device != self._identity.device or identity.inode != self._identity.inode:
                raise OSError("audit log tail cannot be read")
            return _read_fd(fd, limit)
        finally:
            os.close(fd)

    def _read_backup(self, path: Path) -> bytes | None:
        try:
            fd = open_checked(
                self.context,
                path,
                access="readonly",
                create=False,
                planned_kind=SlotKind.LOG,
            )
        except (OSError, ValueError):
            return None
        try:
            validate_fd(self.context, fd, intended=path)
            return _read_fd(fd, MAX_BYTES + _TAIL_WINDOW)
        except (OSError, ValueError):
            return None
        finally:
            os.close(fd)

    def close(self) -> None:
        """Close the descriptor. An incomplete tail stays fail-closed."""
        self._close_active()


AllowlistLog = CheckedLog
