"""Status report. Metadata by default; ``--verify`` hashes note content and does not save."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from llm_wiki.knowledge.config import load_settings
from llm_wiki.knowledge.freshness import retrieval_gate
from llm_wiki.knowledge.index_store import (
    compute_pipeline_digest,
    compute_scan_fingerprint,
    connect_readonly,
)
from llm_wiki.knowledge.output_guard import (
    OutputContext,
    canonical_database_path,
    index_derived_set,
    preflight_outputs,
)
from llm_wiki.knowledge.refresh import (
    OK_VERIFY_MAX_AGE,
    STALL_AFTER,
    _assign_pending,
    _pending_allows_progress,
)
from llm_wiki.knowledge.runlock import WriterLock
from llm_wiki.knowledge.runlog import CheckedLog
from llm_wiki.knowledge.runstate import RunState, StateFileError, parse_stamp
from llm_wiki.knowledge.service import KnowledgeService
from llm_wiki.knowledge.vault import scan_markdown, vault_root

# Imported lazily-looking constants live in refresh to keep one definition.
OK_EXIT = 0
PROBLEM_EXIT = 1


def classify_headline(
    *,
    unusable: bool,
    audit_pending: bool,
    paused: bool,
    running: bool,
    interrupted: bool,
    indexed: bool,
    has_check: bool,
    last_outcome: str | None,
    last_check_age: float | None,
    fingerprint_matches: bool | None,
    scan_complete: bool | None,
    verification_age: float | None,
    consecutive_failures: int,
    pipeline_matches: bool | None,
    retrieval_allowed: bool | None,
) -> str:
    if unusable:
        return "UNUSABLE"
    if audit_pending:
        return "AUDIT"
    if paused:
        return "PAUSED"
    if running:
        return "RUNNING"
    if interrupted:
        return "INTERRUPTED"
    if not indexed and not has_check:
        return "NEVER_RUN"
    if last_outcome == "failed":
        return "FAILING"
    if last_outcome == "degraded" or scan_complete is False:
        return "DEGRADED"
    if pipeline_matches is False or fingerprint_matches is False:
        return "STALE"
    if retrieval_allowed is False:
        return "FAILING"
    if verification_age is None or verification_age < 0 or verification_age > OK_VERIFY_MAX_AGE:
        return "STALE"
    check_recent = last_check_age is not None and last_check_age <= STALL_AFTER
    verify_recent = verification_age <= STALL_AFTER
    if not check_recent and not verify_recent:
        return "STALLED"
    if consecutive_failures > 0:
        return "FAILING"
    if (
        fingerprint_matches
        and pipeline_matches
        and retrieval_allowed
        and scan_complete
        and verification_age is not None
        and verification_age <= OK_VERIFY_MAX_AGE
    ):
        return "OK"
    return "STALE"


def build_status(
    vault: Path,
    database: Path,
    *,
    verify: bool = False,
    show_paths: bool = False,
    now: datetime | None = None,
) -> tuple[dict, int]:
    moment = now or datetime.now(UTC)
    try:
        context = OutputContext.from_vault(vault)
        # Checked before either branch: the writing branch can touch the lock,
        # state, and log names, and both branches can make SQLite touch sidecars.
        preflight_outputs(context, index_derived_set(database))
        state = RunState(database, context)
        state.load()
        lock = WriterLock(database, context)
        acquired = lock.acquire(0)
    except StateFileError:
        return _indeterminate_report(), 2
    except (OSError, ValueError):
        return _refused_report(), 2
    running = False
    interrupted = False
    if acquired:
        try:
            state.load()
            current = state.data.get("current_run")
            if current and not state.data.get("interrupted_run"):
                state.data["interrupted_run"] = dict(current)
                pending = state.data.get("audit")
                if not (isinstance(pending, dict) and pending.get("status") == "pending"):
                    if not _assign_pending(state, "interrupted", str(current["run_id"])):
                        return _audit_report(state), 2
                elif pending.get("event") not in {"", "interrupted"} or (
                    pending.get("event") == "interrupted"
                    and pending.get("run_id") not in {"", str(current["run_id"])}
                ):
                    # A different unresolved event stays. Do not publish over it.
                    pass
                state.save()
            pending = state.data.get("audit")
            if (
                isinstance(pending, dict)
                and pending.get("status") == "pending"
                and pending.get("event") == "interrupted"
            ):
                if not _settle_interrupted_audit(database, state, context):
                    return _audit_report(state), 2
            interrupted = state.data.get("interrupted_run") is not None or current is not None
        except StateFileError:
            return _indeterminate_report(), 2
        except (OSError, ValueError):
            return _refused_report(), 2
        finally:
            lock.release()
    else:
        running = True
        try:
            state.load()
        except StateFileError:
            return _indeterminate_report(), 2

    meta, indexed = _meta(database, context)
    live_fingerprint, live_complete, vault_ok = _scan(vault, database)
    stored_fingerprint = meta.get("scan_fingerprint") if meta else None
    if not vault_ok or not stored_fingerprint or live_fingerprint is None:
        fingerprint_matches = None if not indexed else False
    else:
        fingerprint_matches = stored_fingerprint == live_fingerprint
    stored_complete = None if not meta else meta.get("scan_complete") == "1"
    if stored_complete is False or live_complete is False:
        scan_complete: bool | None = False
    elif stored_complete is None:
        scan_complete = None
    else:
        scan_complete = True

    verified = parse_stamp(meta.get("last_full_hash_verification_at")) if meta else None
    if verified is None:
        verified = parse_stamp(state.data.get("last_full_hash_verification"))
    verification_age = None if verified is None else (moment - verified).total_seconds()
    last = state.data.get("last_check")
    last_at = parse_stamp(last.get("at")) if isinstance(last, dict) else None
    last_age = None if last_at is None else (moment - last_at).total_seconds()
    last_outcome = last.get("outcome") if isinstance(last, dict) else None
    settings = load_settings(vault=vault, index_path=database)
    pipeline_matches: bool | None
    if meta and meta.get("pipeline_digest"):
        pipeline_matches = meta["pipeline_digest"] == compute_pipeline_digest(settings)
    elif indexed:
        pipeline_matches = False
    else:
        pipeline_matches = None
    retrieval_allowed = None if meta is None else retrieval_gate(settings, meta).ok
    basis = "none"
    if isinstance(last, dict) and last.get("mode") == "fast":
        basis = "metadata_fast_check"
    elif verified is not None:
        basis = "full_hash_verified"

    audit_pending = (
        isinstance(state.data.get("audit"), dict) and state.data["audit"].get("status") == "pending"
    )
    headline = classify_headline(
        unusable=state.unusable,
        audit_pending=audit_pending,
        paused=state.paused,
        running=running,
        interrupted=interrupted,
        indexed=indexed,
        has_check=isinstance(last, dict),
        last_outcome=last_outcome if isinstance(last_outcome, str) else None,
        last_check_age=last_age,
        fingerprint_matches=fingerprint_matches,
        scan_complete=scan_complete,
        verification_age=verification_age,
        consecutive_failures=int(state.data["consecutive_failures"]),
        pipeline_matches=pipeline_matches,
        retrieval_allowed=retrieval_allowed,
    )
    report: dict = {
        "state": headline,
        "freshness_basis": basis,
        "last_check": state.data.get("last_check"),
        "last_successful_index": state.data.get("last_successful_index"),
        "last_full_hash_verification": None if verified is None else verified.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_full_outcome": state.data.get("last_full_outcome"),
        "consecutive_failures": state.data["consecutive_failures"],
        "fingerprint_matches": fingerprint_matches,
        "scan_complete": scan_complete,
        "pipeline_matches": pipeline_matches,
        "retrieval_allowed": retrieval_allowed,
        "paused": state.paused,
        "unusable": state.unusable,
        "audit": "pending" if audit_pending else "clear",
    }
    if verify and indexed:
        checked = _verify(vault, database, context)
        report["verify"] = {key: checked[key] for key in ("stale_files", "retrieval_allowed", "scan_complete")}
        if headline == "OK" and (
            checked.get("stale_files") or checked.get("retrieval_allowed") is False
        ):
            headline = "STALE" if checked.get("stale_files") else "FAILING"
            report["state"] = headline
    elif verify:
        report["verify"] = {"error_code": "index_missing"}
        if headline == "OK":
            headline = "FAILING"
            report["state"] = headline
    if show_paths and meta is not None:
        report["skipped"] = _skipped(database, context)
        report["scan_failures"] = meta.get("scan_failures", "[]")
    exit_code = OK_EXIT if headline in {"OK", "PAUSED"} else PROBLEM_EXIT
    return report, exit_code


def _indeterminate_report() -> dict:
    report = _refused_report()
    report["state"] = "INDETERMINATE"
    report["unusable"] = True
    return report


def _refused_report() -> dict:
    return {
        "state": "FAILING",
        "freshness_basis": "none",
        "error_code": "inside_vault",
        "last_check": None,
        "last_successful_index": None,
        "last_full_hash_verification": None,
        "last_full_outcome": None,
        "consecutive_failures": 0,
        "fingerprint_matches": None,
        "scan_complete": None,
        "pipeline_matches": None,
        "retrieval_allowed": False,
        "paused": False,
        "unusable": False,
    }


def _audit_report(state: RunState) -> dict:
    report = _refused_report()
    report["state"] = "AUDIT"
    report["error_code"] = "audit"
    report["audit"] = "pending"
    report["paused"] = state.paused
    report["unusable"] = state.unusable
    return report


def _settle_interrupted_audit(database: Path, state: RunState, context: OutputContext) -> bool:
    """Retry an unconfirmed interrupted record. A confirmed line is not rewritten."""
    log = CheckedLog(
        canonical_database_path(database).parent / "logs" / "auto-index.log", context
    )
    try:
        return _pending_allows_progress(state, log)
    except Exception:
        return False
    finally:
        log.close()


def render_text(report: dict) -> str:
    lines = [
        f"state: {report['state']}",
        f"freshness_basis: {report['freshness_basis']}",
        f"last_check: {_brief(report.get('last_check'))}",
        f"last_successful_index: {_brief(report.get('last_successful_index'))}",
        f"last_full_hash_verification: {report.get('last_full_hash_verification')}",
        f"scan_complete: {report.get('scan_complete')}",
        f"fingerprint_matches: {report.get('fingerprint_matches')}",
        f"consecutive_failures: {report.get('consecutive_failures')}",
    ]
    if report.get("audit") == "pending":
        lines.append("audit: pending")
    if "verify" in report:
        lines.append(f"verify: {report['verify']}")
    return "\n".join(lines)


def _brief(value: object) -> str:
    if not isinstance(value, dict):
        return "none"
    parts = [str(value.get("at") or "none")]
    for key in ("mode", "outcome", "documents"):
        if key in value and value[key] is not None:
            parts.append(f"{key}={value[key]}")
    return " ".join(parts)


def _meta(database: Path, context: OutputContext) -> tuple[dict[str, str] | None, bool]:
    if not database.is_file():
        return None, False
    try:
        connection = connect_readonly(database, context)
    except (OSError, ValueError, sqlite3.DatabaseError):
        return None, False
    try:
        rows = connection.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.DatabaseError:
        return None, False
    finally:
        connection.close()
    return {row["key"]: row["value"] for row in rows}, True


def _scan(vault: Path, database: Path) -> tuple[str | None, bool, bool]:
    try:
        vault_root(vault)
        settings = load_settings(vault=vault, index_path=database)
        files, failures = scan_markdown(vault, settings)
    except (OSError, FileNotFoundError, NotADirectoryError):
        return None, False, False
    return compute_scan_fingerprint(files), not failures, True


def _verify(vault: Path, database: Path, context: OutputContext) -> dict:
    settings = load_settings(vault=vault, index_path=database)
    connection = connect_readonly(database, context)
    try:
        status = KnowledgeService(settings, connection).get_knowledge_status()
    finally:
        connection.close()
    return status


def _skipped(database: Path, context: OutputContext) -> list[dict[str, str | None]]:
    connection = connect_readonly(database, context)
    try:
        rows = connection.execute("SELECT path, reason, rule FROM skipped ORDER BY path").fetchall()
    except sqlite3.DatabaseError:
        return []
    finally:
        connection.close()
    return [{"path": row["path"], "reason": row["reason"], "rule": row["rule"]} for row in rows]
