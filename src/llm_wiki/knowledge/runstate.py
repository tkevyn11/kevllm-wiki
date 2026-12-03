"""Allowlisted run-state file. Unknown keys and free text are dropped on load."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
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
    validate_fd,
)

_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
_RUN_ID = re.compile(r"[0-9a-f]{8}")
_CHECK_MODES = frozenset({"fast", "full"})
_OUTCOMES = frozenset({"success", "degraded", "failed", "environment"})
_FULL_OUTCOMES = frozenset({"success", "degraded", "failed"})
_ERROR_CODES = frozenset(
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
    }
)


def _write_all(fd: int, payload: bytes) -> None:
    """Write every byte. A short, empty, or failed write does not publish."""
    view = memoryview(payload)
    offset = 0
    attempts = 0
    limit = max(len(payload), 1) + 8
    while offset < len(view):
        written = os.write(fd, bytes(view[offset:]))
        attempts += 1
        if isinstance(written, bool) or not isinstance(written, int) or written <= 0:
            raise OSError("incomplete state write")
        if written > len(view) - offset or attempts > limit:
            raise OSError("incomplete state write")
        offset += written


def _read_all(fd: int) -> bytes:
    chunks: list[bytes] = []
    while True:
        block = os.read(fd, 65536)
        if block == b"":
            return b"".join(chunks)
        if not isinstance(block, (bytes, bytearray)):
            raise OSError("incomplete state write")
        chunks.append(bytes(block))


def utc_stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40 or not _STAMP.fullmatch(value):
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _bounded_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > 1_000_000_000:
        return None
    return value


def _token(value: object, allowed: frozenset[str]) -> str | None:
    if not isinstance(value, str) or value not in allowed:
        return None
    return value


class StateFileError(ValueError):
    """An existing run-state file cannot be read or validated.

    A missing file is not this error. Callers must not replace the file.
    """


def _require_boolean_unusable(loaded: dict) -> None:
    """Reject a present unusable field whose JSON type is not boolean.

    An absent unusable key remains allowed. Unknown non-security keys are not
    inspected here; sanitization still drops them.
    """
    if "unusable" not in loaded:
        return
    if type(loaded["unusable"]) is not bool:
        raise StateFileError("unusable field is not boolean")


class RunState:
    def __init__(self, database: Path, context: OutputContext) -> None:
        self.context = require_context(context)
        self.database = canonical_database_path(database)
        self.directory = self.database.parent / "state"
        self.path = self.directory / "run-state.json"
        self.temp_path = self.directory / "run-state.json.tmp"
        self.pause_path = self.directory / "paused"
        self.unusable_path = self.directory / "unusable"
        self.audit_pending_path = self.directory / "audit-pending"
        self.data: dict = _empty()

    def load(self) -> None:
        """Load state. A missing file starts empty. An existing bad file raises.

        Unknown JSON keys are still dropped. Oversized, unreadable, malformed,
        non-object documents, and a present unusable field that is not a JSON
        boolean are indeterminate and must not be replaced.
        """
        self.data = _empty()
        loaded = self._read_existing_document()
        if loaded is None:
            self.data["unusable"] = self.unusable_path.is_file()
            self._apply_audit_marker()
            return
        self.data = _sanitize(loaded)
        if self.unusable_path.is_file():
            self.data["unusable"] = True
        self._apply_audit_marker()

    def _read_existing_document(self) -> dict | None:
        try:
            raw = self._read_state_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StateFileError("unreadable run state") from exc
        if len(raw) > 8192:
            raise StateFileError("oversized run state")
        try:
            loaded = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise StateFileError("malformed run state") from exc
        if not isinstance(loaded, dict):
            raise StateFileError("run state is not an object")
        _require_boolean_unusable(loaded)
        return loaded

    def save(self) -> None:
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(self.temp_path, SlotKind.STATE),
            PlannedPath(self.path, SlotKind.STATE),
            PlannedPath(self.audit_pending_path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        self._save_with_preflight(preflight)

    @property
    def paused(self) -> bool:
        return self.pause_path.is_file()

    def set_paused(self, paused: bool) -> None:
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(self.pause_path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        ensure_directory(self.context, self.directory, preflight=preflight)
        if paused:
            existed = self.pause_path.exists()
            fd = open_checked(
                self.context,
                self.pause_path,
                access="rwlock",
                preflight=preflight,
                create=not existed,
                planned_kind=SlotKind.STATE,
            )
            try:
                validate_fd(self.context, fd, intended=self.pause_path)
                if existed:
                    os.ftruncate(fd, 0)
            finally:
                os.close(fd)
            return
        if not self.pause_path.exists():
            return
        fd = open_checked(
            self.context,
            self.pause_path,
            access="readonly",
            preflight=preflight,
            create=False,
            planned_kind=SlotKind.STATE,
        )
        try:
            validate_fd(self.context, fd, intended=self.pause_path)
        finally:
            os.close(fd)
        self.pause_path.unlink()

    @property
    def unusable(self) -> bool:
        return bool(self.data.get("unusable")) or self.unusable_path.is_file()

    def set_unusable(self, unusable: bool) -> None:
        # Preflight marker and state destinations before any mutation.
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(self.unusable_path, SlotKind.STATE),
            PlannedPath(self.audit_pending_path, SlotKind.STATE),
            PlannedPath(self.temp_path, SlotKind.STATE),
            PlannedPath(self.path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        ensure_directory(self.context, self.directory, preflight=preflight)
        if unusable:
            self.data["unusable"] = True
            # Marker first, then the state file. An unsafe state destination
            # was already refused by preflight, so the marker is not created.
            existed = self.unusable_path.exists()
            fd = open_checked(
                self.context,
                self.unusable_path,
                access="rwlock",
                preflight=preflight,
                create=not existed,
                planned_kind=SlotKind.STATE,
            )
            try:
                validate_fd(self.context, fd, intended=self.unusable_path)
                if existed:
                    os.ftruncate(fd, 0)
            finally:
                os.close(fd)
            self._save_with_preflight(preflight)
            return
        # A missing state file is not unusable. An existing file that cannot be
        # read or parsed is indeterminate, so the clear stops before publishing
        # unusable=false and before removing a marker.
        if self._clear_requires_marker():
            self._ensure_marker(preflight)
        self.data["unusable"] = False
        self._save_with_preflight(preflight)
        if self.unusable_path.exists():
            self._unlink_validated(self.unusable_path, preflight)

    def _clear_requires_marker(self) -> bool:
        # Read first. An unreadable or malformed file raises before a marker
        # can be removed or a cleared document can be published.
        persisted = self._persisted_unusable()
        return persisted or bool(self.data.get("unusable")) or self.unusable_path.is_file()

    def _persisted_unusable(self) -> bool:
        """True when the state file says unusable. Missing file is False.

        Permission errors and malformed JSON raise. They are not treated as a
        usable index.
        """
        loaded = self._read_existing_document()
        if loaded is None:
            return False
        return loaded.get("unusable") is True

    def _read_state_bytes(self) -> bytes:
        return self.path.read_bytes()

    def _ensure_marker(self, preflight) -> None:
        """Create or validate the marker. Does not remove it."""
        existed = self.unusable_path.exists()
        fd = open_checked(
            self.context,
            self.unusable_path,
            access="readonly" if existed else "rwlock",
            preflight=preflight,
            create=not existed,
            planned_kind=SlotKind.STATE,
        )
        try:
            validate_fd(self.context, fd, intended=self.unusable_path)
        finally:
            os.close(fd)
        if not self.unusable_path.is_file():
            raise OSError("unusable marker was not established")

    def _unlink_validated(self, path: Path, preflight) -> None:
        fd = open_checked(
            self.context,
            path,
            access="readonly",
            preflight=preflight,
            create=False,
            planned_kind=SlotKind.STATE,
        )
        try:
            validate_fd(self.context, fd, intended=path)
        finally:
            os.close(fd)
        path.unlink()

    def _audit_is_pending(self) -> bool:
        audit = self.data.get("audit")
        return isinstance(audit, dict) and audit.get("status") == "pending"

    def _apply_audit_marker(self) -> None:
        """A present marker means unresolved. A real marker identity wins.

        An empty or malformed marker does not erase a pending identity that is
        still stored in the JSON file.
        """
        marker = self._read_audit_marker()
        if marker is None:
            return
        if marker.get("event") and marker.get("run_id"):
            self.data["audit"] = marker
            return
        current = self.data.get("audit")
        if (
            isinstance(current, dict)
            and current.get("status") == "pending"
            and current.get("event")
            and current.get("run_id")
        ):
            return
        self.data["audit"] = marker

    def _read_audit_marker(self) -> dict | None:
        path = self.audit_pending_path
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StateFileError("unreadable audit marker") from exc
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(path, SlotKind.STATE),
        )
        try:
            preflight = preflight_outputs(self.context, planned)
            fd = open_checked(
                self.context,
                path,
                access="readonly",
                preflight=preflight,
                create=False,
                planned_kind=SlotKind.STATE,
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise StateFileError("unreadable audit marker") from exc
        try:
            validate_fd(self.context, fd, intended=path)
            raw = _read_all(fd)
        except (OSError, ValueError) as exc:
            raise StateFileError("unreadable audit marker") from exc
        finally:
            os.close(fd)
        if len(raw) > 512:
            return {"status": "pending", "event": "", "run_id": ""}
        try:
            loaded = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            return {"status": "pending", "event": "", "run_id": ""}
        parsed = _audit(loaded)
        if parsed is None:
            return {"status": "pending", "event": "", "run_id": ""}
        return parsed

    def _publish_audit_marker(self, preflight) -> None:
        """Write the pending identity in place. Presence itself means unresolved."""
        audit = self.data.get("audit")
        if not isinstance(audit, dict):
            raise OSError("audit marker is not pending")
        payload = (
            json.dumps(
                {
                    "status": "pending",
                    "event": str(audit.get("event") or ""),
                    "run_id": str(audit.get("run_id") or ""),
                },
                sort_keys=True,
                ensure_ascii=True,
            )
            + "\n"
        ).encode("utf-8")
        if len(payload) > 512:
            raise OSError("audit marker is not bounded")
        if self.audit_pending_path.exists() or self.audit_pending_path.is_symlink():
            raise OSError("refusing to replace audit marker")
        fd = open_checked(
            self.context,
            self.audit_pending_path,
            access="rwlock",
            preflight=preflight,
            create=True,
            planned_kind=SlotKind.STATE,
        )
        try:
            validate_fd(self.context, fd, intended=self.audit_pending_path)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            _write_all(fd, payload)
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            if _read_all(fd) != payload:
                raise OSError("incomplete audit marker")
        finally:
            os.close(fd)

    def ensure_verified_marker(self) -> None:
        """Publish a missing marker and read it back before JSON is cleared.

        An existing marker is not rewritten. A different or unreadable identity
        refuses the acknowledgement.
        """
        if not self._audit_is_pending():
            raise OSError("audit marker is not pending")
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(self.audit_pending_path, SlotKind.STATE),
            PlannedPath(self.temp_path, SlotKind.STATE),
            PlannedPath(self.path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        self._ensure_audit_marker(preflight)
        confirmed = self._read_audit_marker()
        audit = self.data["audit"]
        if (
            confirmed is None
            or confirmed.get("event") != audit.get("event")
            or confirmed.get("run_id") != audit.get("run_id")
            or not confirmed.get("event")
            or not confirmed.get("run_id")
        ):
            raise OSError("audit marker was not verified")

    def _ensure_audit_marker(self, preflight) -> None:
        audit = self.data.get("audit")
        if not isinstance(audit, dict):
            raise OSError("audit marker is not pending")
        desired = (str(audit.get("event") or ""), str(audit.get("run_id") or ""))
        if not desired[0] or not desired[1]:
            raise OSError("audit marker is not pending")
        if self.audit_pending_path.exists() or self.audit_pending_path.is_symlink():
            current = self._read_audit_marker()
            found = (
                str(current.get("event") or ""),
                str(current.get("run_id") or ""),
            ) if current is not None else ("", "")
            if found != desired:
                raise OSError("refusing to replace audit marker")
            return
        self._publish_audit_marker(preflight)

    def release_audit_marker(self) -> None:
        """Remove the marker only after the cleared state file has verified."""
        path = self.audit_pending_path
        if not path.exists() and not path.is_symlink():
            return
        planned = (
            PlannedPath(self.directory, SlotKind.DIRECTORY),
            PlannedPath(path, SlotKind.STATE),
        )
        preflight = preflight_outputs(self.context, planned)
        self._unlink_validated(path, preflight)

    def _save_with_preflight(self, preflight) -> None:
        ensure_directory(self.context, self.directory, preflight=preflight)
        if self._audit_is_pending():
            # Same identity is left untouched. A different identity is refused
            # before the JSON replacement.
            self._ensure_audit_marker(preflight)
        payload = (json.dumps(_sanitize(self.data), sort_keys=True, ensure_ascii=True) + "\n").encode(
            "utf-8"
        )
        create_temp = not self.temp_path.exists()
        fd = open_checked(
            self.context,
            self.temp_path,
            access="rwlock",
            preflight=preflight,
            create=create_temp,
            planned_kind=SlotKind.STATE,
        )
        temp_identity = None
        try:
            temp_identity = validate_fd(self.context, fd, intended=self.temp_path)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            _write_all(fd, payload)
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            if _read_all(fd) != payload:
                raise OSError("incomplete state write")
        finally:
            os.close(fd)
        if self.path.exists():
            final_fd = open_checked(
                self.context,
                self.path,
                access="rwlock",
                preflight=preflight,
                create=False,
                planned_kind=SlotKind.STATE,
            )
            os.close(final_fd)
        os.replace(self.temp_path, self.path)
        check_fd = open_checked(
            self.context,
            self.path,
            access="rwlock",
            create=False,
            planned_kind=SlotKind.STATE,
        )
        try:
            final_identity = validate_fd(self.context, check_fd, intended=self.path)
            if temp_identity is not None and (
                final_identity.device != temp_identity.device
                or final_identity.inode != temp_identity.inode
            ):
                raise ValueError("refusing to write inside the vault")
            os.lseek(check_fd, 0, os.SEEK_SET)
            if _read_all(check_fd) != payload:
                raise OSError("incomplete state write")
        finally:
            os.close(check_fd)


def _empty() -> dict:
    return {
        "last_check": None,
        "last_successful_index": None,
        "last_full_hash_verification": None,
        "last_full_outcome": None,
        "consecutive_failures": 0,
        "next_attempt_not_before": None,
        "current_run": None,
        "interrupted_run": None,
        "audit": None,
        "unusable": False,
    }


def _sanitize(loaded: dict) -> dict:
    data = _empty()
    data["last_check"] = _check(loaded.get("last_check"))
    data["last_successful_index"] = _success(loaded.get("last_successful_index"))
    verified = parse_stamp(loaded.get("last_full_hash_verification"))
    data["last_full_hash_verification"] = utc_stamp(verified) if verified else None
    data["last_full_outcome"] = _token(loaded.get("last_full_outcome"), _FULL_OUTCOMES)
    failures = _bounded_int(loaded.get("consecutive_failures"))
    data["consecutive_failures"] = 0 if failures is None else failures
    nxt = parse_stamp(loaded.get("next_attempt_not_before"))
    data["next_attempt_not_before"] = utc_stamp(nxt) if nxt else None
    data["current_run"] = _current(loaded.get("current_run"))
    data["interrupted_run"] = _current(loaded.get("interrupted_run"))
    data["audit"] = _audit(loaded.get("audit"))
    data["unusable"] = loaded.get("unusable") is True
    return data


def _check(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    moment = parse_stamp(value.get("at"))
    mode = _token(value.get("mode"), _CHECK_MODES)
    outcome = _token(value.get("outcome"), _OUTCOMES)
    duration = _bounded_int(value.get("duration_ms"))
    exit_code = _bounded_int(value.get("exit_code"))
    error = _token(value.get("error_code"), _ERROR_CODES)
    if None in (moment, mode, outcome, duration, exit_code, error):
        return None
    return {
        "at": utc_stamp(moment),
        "mode": mode,
        "outcome": outcome,
        "duration_ms": duration,
        "exit_code": exit_code,
        "error_code": error,
    }


def _success(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    moment = parse_stamp(value.get("at"))
    counts = {
        key: _bounded_int(value.get(key))
        for key in ("documents", "updated", "removed", "renamed", "skipped")
    }
    if moment is None or any(item is None for item in counts.values()):
        return None
    return {"at": utc_stamp(moment), **counts}


def _audit(value: object) -> dict | None:
    """Pending audit failure. A missing key is the legacy, resolved state.

    A recorded marker is stored as null. Any other present value stays pending
    so a damaged field cannot be reloaded as a successful audit.
    """
    if value is None:
        return None
    if isinstance(value, dict) and value.get("status") == "recorded":
        return None
    event = ""
    run_id = ""
    if isinstance(value, dict):
        raw_event = value.get("event")
        raw_run = value.get("run_id")
        if isinstance(raw_event, str):
            event = raw_event
        if isinstance(raw_run, str):
            run_id = raw_run
    return {"status": "pending", "event": event, "run_id": run_id}


def _current(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    run_id = value.get("run_id")
    moment = parse_stamp(value.get("started_at"))
    if not isinstance(run_id, str) or _RUN_ID.fullmatch(run_id) is None or moment is None:
        return None
    return {"run_id": run_id, "started_at": utc_stamp(moment)}
