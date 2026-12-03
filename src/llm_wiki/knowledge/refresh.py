"""One incremental index pass, with a guarded stat-only fast path."""

from __future__ import annotations

import os
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from llm_wiki.knowledge.config import Settings, load_settings
from llm_wiki.knowledge.index_store import (
    FtsCapabilityError,
    IndexIntegrityError,
    compute_pipeline_digest,
    compute_scan_fingerprint,
    connect_readonly,
    index_vault,
)
from llm_wiki.knowledge.output_guard import (
    OutputContext,
    SlotKind,
    canonical_database_path,
    database_connect_set,
    index_derived_set,
    open_checked,
    preflight_outputs,
    require_context,
)
from llm_wiki.knowledge.runlock import WriterLock
from llm_wiki.knowledge.runlog import CheckedLog, LogEvent, code_site, exc_numbers, exc_type_name
from llm_wiki.knowledge.runstate import RunState, StateFileError, parse_stamp, utc_stamp
from llm_wiki.knowledge.vault import scan_markdown, vault_root

SQLITE_HEADER = b"SQLite format 3\x00"
_HEADER_BYTES = len(SQLITE_HEADER)

FULL_VERIFY_INTERVAL = 3600
OK_VERIFY_MAX_AGE = 5400
STALL_AFTER = 900
COOLDOWN = 120
BACKOFF = 1800
FAILURES_BEFORE_BACKOFF = 3


def fast_path_block_reason(
    *,
    force: bool,
    interrupted: bool,
    unusable: bool,
    database_readable: bool,
    meta: dict[str, str] | None,
    live_fingerprint: str | None,
    live_scan_complete: bool,
    vault_readable: bool,
    pipeline_digest: str,
    now: datetime,
    consecutive_failures: int,
    last_full_outcome: str | None,
) -> str | None:
    """Return why a fast check is forbidden, or None when every safeguard holds."""
    if force:
        return "force"
    if interrupted:
        return "interrupted"
    if unusable:
        return "unusable"
    if not vault_readable or not live_scan_complete or live_fingerprint is None:
        return "live_scan_incomplete"
    if not database_readable or meta is None:
        return "database_unreadable"
    if meta.get("schema_version") != "1":
        return "schema_mismatch"
    if meta.get("scan_complete") != "1":
        return "scan_incomplete_stored"
    stored_fingerprint = meta.get("scan_fingerprint")
    stored_pipeline = meta.get("pipeline_digest")
    verified = parse_stamp(meta.get("last_full_hash_verification_at"))
    if not stored_fingerprint:
        return "fingerprint_missing"
    if not stored_pipeline:
        return "pipeline_missing"
    if verified is None:
        return "verification_missing"
    if verified > now:
        return "verification_future"
    if now - verified >= timedelta(seconds=FULL_VERIFY_INTERVAL):
        return "verification_stale"
    if stored_fingerprint != live_fingerprint:
        return "fingerprint_mismatch"
    if stored_pipeline != pipeline_digest:
        return "pipeline_mismatch"
    if consecutive_failures != 0 or last_full_outcome != "success":
        return "previous_unhealthy"
    return None


def run_once(
    vault: Path,
    database: Path,
    *,
    scheduled: bool = False,
    force: bool = False,
    wait_seconds: float = 0,
    config_path: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Refresh the index. Returns a process exit code. Never deletes the database."""
    moment = now or datetime.now(UTC)
    try:
        context = OutputContext.from_vault(vault)
        preflight_outputs(context, index_derived_set(database))
        state = RunState(database, context)
        state.load()
        log_path = canonical_database_path(database).parent / "logs" / "auto-index.log"
        lock = WriterLock(database, context)
    except StateFileError:
        return 2
    except (OSError, ValueError):
        return 2
    trigger = "force" if force else ("scheduled" if scheduled else "manual")
    try:
        if not lock.acquire(wait_seconds=max(0.0, wait_seconds)):
            return 75
    except (OSError, ValueError):
        return 2
    try:
        log = CheckedLog(log_path, context)
    except (OSError, ValueError):
        lock.release()
        return 2
    run_id = secrets.token_hex(4)
    started = time.perf_counter()
    try:
        try:
            state.load()
            if state.unusable:
                return _finish(
                    4,
                    _emit(
                        log,
                        _event(
                            "unusable",
                            trigger=trigger,
                            outcome="failed",
                            error_code="unusable",
                            exit_code=4,
                        ),
                    ),
                )
            # Readiness is a point-in-time read. It must run before reconciliation
            # can save state or remove the audit marker. It does not make a later
            # append succeed.
            if not _audit_tail_ready(log):
                return 2
            if not _pending_allows_progress(state, log):
                return 2
            if scheduled and not force:
                skipped = _scheduled_skip(state, moment)
                if skipped is not None:
                    return _audited(
                        state,
                        log,
                        _event(
                            "skip",
                            trigger="scheduled",
                            outcome="skipped",
                            error_code=skipped,
                            exit_code=0,
                        ),
                        0,
                    )
            interrupted = _note_interruption(state)
            rollback = _clock_rolled_back(state, moment)
            if interrupted:
                marker = state.data.get("interrupted_run") or {}
                marker_id = str(marker.get("run_id") or run_id)
                found = log.has_complete_record("interrupted", marker_id)
                if found is None:
                    return 2
                if not found and _audited(
                    state,
                    log,
                    _event(
                        "interrupted",
                        run_id=marker_id,
                        trigger=trigger,
                        outcome="failed",
                        error_code="interrupted",
                        exit_code=0,
                    ),
                    0,
                ) != 0:
                    # The index is not opened until this required record is accepted.
                    return 2
            state.data["current_run"] = {"run_id": run_id, "started_at": utc_stamp(moment)}
            state.save()
            code, mode, error_code, counts = _pass(
                vault,
                database,
                context=context,
                state=state,
                force=force or interrupted or rollback,
                config_path=config_path,
                now=moment,
            )
            duration_ms = int((time.perf_counter() - started) * 1000)
            outcome = _outcome_for(code)
            _record(state, moment, mode, outcome, error_code, code, duration_ms, counts)
            state.data["current_run"] = None
            if code == 0 and mode == "full" and counts.get("verification_complete", True):
                state.data["interrupted_run"] = None
            if not _assign_pending(state, "run_end", run_id):
                return 2 if code == 0 else code
            try:
                if code == 4:
                    state.set_unusable(True)
                else:
                    state.save()
            except (OSError, ValueError, StateFileError):
                return 2 if code == 0 else code
            module, function, line = ("", "", 0)
            logged = _emit(
                log,
                LogEvent(
                    event="run_end",
                    run_id=run_id,
                    mode=mode,
                    trigger=trigger,
                    outcome=outcome,
                    error_code=error_code,
                    exit_code=code,
                    duration_ms=duration_ms,
                    documents=counts.get("documents", 0),
                    updated=counts.get("updated", 0),
                    removed=counts.get("removed", 0),
                    renamed=counts.get("renamed", 0),
                    skipped=counts.get("skipped", 0),
                    scan_failures=counts.get("scan_failures", 0),
                    read_errors=counts.get("read_errors", 0),
                    consecutive_failures=int(state.data["consecutive_failures"]),
                    module=module,
                    function=function,
                    line=line,
                ),
            )
            if logged and not _clear_audit(state):
                logged = False
            return _finish(code, logged)
        except StateFileError:
            return 2
        except Exception as exc:  # noqa: BLE001 - scheduler must classify unknown failures
            return _fail(state, log, run_id, trigger, exc, started, moment)
        finally:
            lock.release()
    finally:
        log.close()


def clear_unusable(vault: Path, database: Path) -> int:
    """Clear only the unusable flag. Other run-state is reloaded under the writer lock."""
    try:
        context = OutputContext.from_vault(vault)
        preflight_outputs(context, index_derived_set(database))
        state = RunState(database, context)
        state.load()
        lock = WriterLock(database, context)
    except StateFileError:
        return 2
    except (OSError, ValueError):
        return 2
    try:
        if not lock.acquire(0):
            return 75
    except (OSError, ValueError):
        return 2
    try:
        state.load()
        state.set_unusable(False)
        return 0
    except (OSError, ValueError):
        return 2
    finally:
        lock.release()


def _note_interruption(state: RunState) -> bool:
    """Keep a durable marker until a successful full verification clears it."""
    current = state.data.get("current_run")
    if current and not state.data.get("interrupted_run"):
        state.data["interrupted_run"] = dict(current)
    return state.data.get("interrupted_run") is not None


def _clock_rolled_back(state: RunState, moment: datetime) -> bool:
    """A future stored timestamp means the clock moved backward."""
    last = state.data.get("last_check")
    if isinstance(last, dict):
        seen = parse_stamp(last.get("at"))
        if seen is not None and seen > moment:
            return True
    verified = parse_stamp(state.data.get("last_full_hash_verification"))
    return verified is not None and verified > moment


def _scheduled_skip(state: RunState, moment: datetime) -> str | None:
    if state.paused:
        return "paused"
    last = state.data.get("last_check")
    if isinstance(last, dict):
        seen = parse_stamp(last.get("at"))
        if seen is not None and seen <= moment and moment - seen < timedelta(seconds=COOLDOWN):
            return "cooldown"
    if int(state.data["consecutive_failures"]) >= FAILURES_BEFORE_BACKOFF:
        nxt = parse_stamp(state.data.get("next_attempt_not_before"))
        if nxt is not None and moment < nxt:
            return "backoff"
    return None


def _pass(
    vault: Path,
    database: Path,
    *,
    context: OutputContext,
    state: RunState,
    force: bool,
    config_path: Path | None,
    now: datetime,
) -> tuple[int, str, str, dict]:
    settings = load_settings(vault=vault, index_path=database, config_path=config_path)
    if _file_is_not_a_database(database, context):
        raise sqlite3.DatabaseError("malformed")
    live_fingerprint, live_complete, vault_readable = _live_scan(vault, settings)
    meta, readable = _read_meta(database, context)
    reason = fast_path_block_reason(
        force=force,
        interrupted=False,
        unusable=False,
        database_readable=readable,
        meta=meta,
        live_fingerprint=live_fingerprint,
        live_scan_complete=live_complete,
        vault_readable=vault_readable,
        pipeline_digest=compute_pipeline_digest(settings),
        now=now,
        consecutive_failures=int(state.data["consecutive_failures"]),
        last_full_outcome=state.data.get("last_full_outcome"),
    )
    if reason is None:
        return 0, "fast", "none", {"documents": _document_count(database, context), "skipped": 0}
    stats = index_vault(vault, database, config_path=config_path, indexed_at=now)
    counts = {
        "documents": int(stats["documents"]),
        "updated": int(stats["updated"]),
        "removed": int(stats["removed"]),
        "renamed": int(stats["renamed"]),
        "skipped": int(stats["skipped"]),
        "scan_failures": len(stats["scan_failures"]),
        "read_errors": int(stats["read_errors"]),
        "verification_complete": bool(stats["verification_complete"]),
    }
    if stats["verification_complete"]:
        return 0, "full", "none", counts
    error = "scan_incomplete" if not stats["scan_complete"] else "read_error"
    return 3, "full", error, counts


def _read_header(fd: int) -> bytes:
    """At most the 16-byte SQLite header. Never reads the whole file."""
    return os.read(fd, _HEADER_BYTES)


def _file_is_not_a_database(database: Path, context: OutputContext) -> bool:
    """True when an existing file is not a SQLite database. Missing files are new indexes.

    The database family is preflighted before the header read. An unsafe path
    raises ``ValueError``; the connect goes through ``connect_readonly``.
    """
    ctx = require_context(context)
    preflight = preflight_outputs(ctx, database_connect_set(database, writable=False))
    canonical = canonical_database_path(database)
    if not canonical.is_file():
        return False
    try:
        fd = open_checked(
            ctx,
            canonical,
            access="readonly",
            preflight=preflight,
            planned_kind=SlotKind.DATABASE,
        )
    except OSError:
        return True
    try:
        header = _read_header(fd)
    except OSError:
        return True
    finally:
        os.close(fd)
    if header != SQLITE_HEADER:
        return True
    try:
        connection = connect_readonly(database, ctx)
    except (OSError, sqlite3.DatabaseError):
        return True
    try:
        connection.execute("PRAGMA schema_version").fetchone()
    except sqlite3.DatabaseError:
        return True
    else:
        return False
    finally:
        connection.close()


def _live_scan(vault: Path, settings: Settings) -> tuple[str | None, bool, bool]:
    try:
        vault_root(vault)
    except (OSError, FileNotFoundError, NotADirectoryError):
        return None, False, False
    try:
        files, failures = scan_markdown(vault, settings)
    except OSError:
        return None, False, True
    return compute_scan_fingerprint(files), not failures, True


def _read_meta(database: Path, context: OutputContext) -> tuple[dict[str, str] | None, bool]:
    ctx = require_context(context)
    if not database.is_file():
        return None, False
    try:
        connection = connect_readonly(database, ctx)
    except (OSError, ValueError, sqlite3.DatabaseError):
        return None, False
    try:
        rows = connection.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.DatabaseError:
        return None, False
    finally:
        connection.close()
    return {row["key"]: row["value"] for row in rows}, True


def _document_count(database: Path, context: OutputContext) -> int:
    ctx = require_context(context)
    try:
        connection = connect_readonly(database, ctx)
    except (OSError, ValueError, sqlite3.DatabaseError):
        return 0
    try:
        return int(connection.execute("SELECT count(*) FROM documents").fetchone()[0])
    except sqlite3.DatabaseError:
        return 0
    finally:
        connection.close()


def _record(
    state: RunState,
    moment: datetime,
    mode: str,
    outcome: str,
    error_code: str,
    exit_code: int,
    duration_ms: int,
    counts: dict,
) -> None:
    state.data["last_check"] = {
        "at": utc_stamp(moment),
        "mode": mode,
        "outcome": outcome,
        "duration_ms": duration_ms,
        "exit_code": exit_code,
        "error_code": error_code,
    }
    if mode == "full":
        state.data["last_full_outcome"] = outcome if outcome in {"success", "degraded", "failed"} else "failed"
        if outcome == "success" and counts.get("verification_complete", True):
            state.data["consecutive_failures"] = 0
            state.data["next_attempt_not_before"] = None
            state.data["last_full_hash_verification"] = utc_stamp(moment)
            state.data["last_successful_index"] = {
                "at": utc_stamp(moment),
                "documents": counts.get("documents", 0),
                "updated": counts.get("updated", 0),
                "removed": counts.get("removed", 0),
                "renamed": counts.get("renamed", 0),
                "skipped": counts.get("skipped", 0),
            }
        else:
            failures = int(state.data["consecutive_failures"]) + 1
            state.data["consecutive_failures"] = failures
            if failures >= FAILURES_BEFORE_BACKOFF:
                state.data["next_attempt_not_before"] = utc_stamp(
                    moment + timedelta(seconds=BACKOFF)
                )


def _outcome_for(code: int) -> str:
    if code == 0:
        return "success"
    if code == 3:
        return "degraded"
    if code == 2:
        return "environment"
    return "failed"


def _fail(
    state: RunState,
    log: CheckedLog,
    run_id: str,
    trigger: str,
    exc: Exception,
    started: float,
    moment: datetime,
) -> int:
    duration_ms = int((time.perf_counter() - started) * 1000)
    corruption = _is_corruption(exc)
    locked = _is_locked(exc)
    if corruption:
        code, error, outcome = 4, "malformed", "failed"
    elif isinstance(exc, FtsCapabilityError):
        code, error, outcome = 2, "fts_capability", "environment"
    elif isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        code, error, outcome = 1, "vault_unavailable", "failed"
    elif isinstance(exc, (ValueError, TypeError)) and not isinstance(exc, IndexIntegrityError):
        code, error, outcome = 2, "config", "environment"
    elif locked:
        code, error, outcome = 1, "database_locked", "failed"
    else:
        code, error, outcome = 1, "unexpected", "failed"
    if not corruption:
        failures = int(state.data["consecutive_failures"]) + 1
        state.data["consecutive_failures"] = failures
        if failures >= FAILURES_BEFORE_BACKOFF:
            state.data["next_attempt_not_before"] = utc_stamp(moment + timedelta(seconds=BACKOFF))
    state.data["last_check"] = {
        "at": utc_stamp(moment),
        "mode": "full",
        "outcome": outcome,
        "duration_ms": duration_ms,
        "exit_code": code,
        "error_code": error,
    }
    state.data["last_full_outcome"] = "failed"
    state.data["current_run"] = None
    event_name = "unusable" if corruption else "run_end"
    if not _assign_pending(state, event_name, run_id):
        return _finish(code, False)
    try:
        if corruption:
            state.set_unusable(True)
        else:
            state.save()
    except (OSError, ValueError):
        # A refused state write leaves the previous files as they were. The
        # exit code still reports the original failure.
        pass
    errno, winerror = exc_numbers(exc)
    module, function, line = code_site(exc)
    # One audit attempt. Its failure must not replace the operational code.
    logged = _emit(
        log,
        LogEvent(
            event=event_name,
            run_id=run_id,
            mode="full",
            trigger=trigger,
            outcome=outcome,
            error_code=error,
            exc_type=exc_type_name(exc),
            os_errno=errno,
            winerror=winerror,
            exit_code=code,
            duration_ms=duration_ms,
            consecutive_failures=int(state.data["consecutive_failures"]),
            module=module,
            function=function,
            line=line,
        ),
    )
    if logged:
        _clear_audit(state)
    return _finish(code, logged)


def _is_corruption(exc: BaseException) -> bool:
    if isinstance(exc, IndexIntegrityError):
        return True
    if isinstance(exc, sqlite3.OperationalError):
        return False
    return isinstance(exc, sqlite3.DatabaseError)


def _is_locked(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _event(event: str, run_id: str = "00000000", **kwargs: object) -> LogEvent:
    if run_id == "00000000":
        run_id = secrets.token_hex(4)
    payload: dict = {"event": event, "run_id": run_id}
    payload.update(kwargs)
    return LogEvent(**payload)  # type: ignore[arg-type]


def _emit(log: CheckedLog, event: LogEvent) -> bool:
    """True only when emit accepted the complete record.

    Exceptions stay inside this boundary. A failure does not write a follow-up
    record and does not include the exception text.
    """
    try:
        return log.emit(event) is True
    except Exception:
        return False


def _clear_audit(state: RunState) -> bool:
    """Clear pending only after the replaced state verifies and the marker is gone.

    A failure after ``os.replace`` can already have published ``audit: null``.
    The marker stays until that publication verifies, so a new process still
    sees the audit as unresolved.
    """
    previous = state.data.get("audit")
    try:
        state.ensure_verified_marker()
    except (OSError, ValueError, StateFileError):
        return False
    state.data["audit"] = None
    try:
        state.save()
    except (OSError, ValueError, StateFileError):
        state.data["audit"] = previous
        return False
    try:
        state.release_audit_marker()
    except (OSError, ValueError, StateFileError):
        state.data["audit"] = previous
        return False
    return True


def _audited(state: RunState, log: CheckedLog, event: LogEvent, code: int) -> int:
    """Persist the pending audit before the write, and clear it only after success."""
    if not _assign_pending(state, event.event, event.run_id):
        return 2 if code == 0 else code
    try:
        state.save()
    except (OSError, ValueError, StateFileError):
        return 2 if code == 0 else code
    logged = _emit(log, event)
    if logged and not _clear_audit(state):
        logged = False
    return _finish(code, logged)


def _audit_tail_ready(log: CheckedLog) -> bool:
    """True when the active tail can accept an append. This does not write.

    Called under the writer lock after the unusable return and before pending
    reconciliation. A refusal does not emit a record or change run state.
    Passing does not promise that a later append will succeed.
    """
    try:
        return log.accepts_append()
    except Exception:
        return False


def _pending_allows_progress(state: RunState, log: CheckedLog) -> bool:
    """True when no required audit is still unresolved.

    Tail integrity is required before a historical match can clear the marker
    and before indexing may continue. A torn or unreadable tail is not repaired.
    """
    pending = state.data.get("audit")
    if not isinstance(pending, dict) or pending.get("status") != "pending":
        return True
    if not log.accepts_append():
        return False
    event = pending.get("event")
    run_id = pending.get("run_id")
    if not isinstance(event, str) or not isinstance(run_id, str) or not event or not run_id:
        return False
    found = log.has_complete_record(event, run_id)
    if found is None:
        return False
    if found:
        return _clear_audit(state)
    if event != "interrupted":
        return False
    logged = _emit(
        log,
        _event(
            "interrupted",
            run_id=run_id,
            trigger="none",
            outcome="failed",
            error_code="interrupted",
            exit_code=0,
        ),
    )
    if not logged:
        return False
    return _clear_audit(state)


def _assign_pending(state: RunState, event: str, run_id: str) -> bool:
    """Keep an existing pending identity. One event is pending at a time."""
    current = state.data.get("audit")
    if isinstance(current, dict) and current.get("status") == "pending":
        if current.get("event") != event or current.get("run_id") != run_id:
            return False
        return True
    state.data["audit"] = {"status": "pending", "event": event, "run_id": run_id}
    return True


def _finish(code: int, logged: bool) -> int:
    """Keep a non-zero operational result. A missing audit record is not success."""
    if logged or code != 0:
        return code
    return 2
