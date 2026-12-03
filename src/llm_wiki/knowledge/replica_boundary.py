"""Explicit restricted-replica MCP boundary.

Replica mode opens only caller-supplied vault, index, and manifest paths.
Production environment variables are not applied. A directory is not trusted
merely because it resembles a vault layout; the index must carry a verified
manifest stamp that matches the loaded manifest.

Application-level checks do not replace OS-level isolation against malicious
same-user processes.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from llm_wiki.knowledge.allowlist_manifest import AllowlistManifest, ManifestError, load_manifest
from llm_wiki.knowledge.config import Settings, load_settings
from llm_wiki.knowledge.index_store import assert_fts_capabilities, connect_readonly
from llm_wiki.knowledge.output_guard import OutputContext
from llm_wiki.knowledge.protected_roots import path_under_protected_root

_CONTEXT: "ReplicaContext | None" = None


@dataclass(frozen=True)
class ReplicaContext:
    manifest: AllowlistManifest
    manifest_path: Path
    vault: Path
    index_path: Path
    settings: Settings
    config_path: Path | None = None

    @property
    def allowed_paths(self) -> frozenset[str]:
        return self.manifest.approved_paths


class ReplicaBoundaryError(RuntimeError):
    """Replica configuration or verification failed."""


def enable_replica_context(context: ReplicaContext) -> None:
    global _CONTEXT
    _CONTEXT = context


def disable_replica_context() -> None:
    global _CONTEXT
    _CONTEXT = None


def replica_mode_enabled() -> bool:
    return _CONTEXT is not None


def replica_context() -> ReplicaContext:
    if _CONTEXT is None:
        raise ReplicaBoundaryError("replica context is not configured")
    return _CONTEXT


def _require_safe_path(path: Path, label: str) -> Path:
    if not path.is_absolute():
        raise ReplicaBoundaryError(f"{label} must be an absolute path")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ReplicaBoundaryError(f"{label} does not exist") from exc
    if path_under_protected_root(resolved):
        raise ReplicaBoundaryError(f"{label} is under a protected root")
    return resolved


def open_verified_replica(
    *,
    vault: Path,
    index_path: Path,
    manifest_path: Path,
    config_path: Path | None = None,
) -> tuple[Settings, sqlite3.Connection, ReplicaContext]:
    """Validate paths and manifest stamps, then return a read-only connection."""
    assert_fts_capabilities()
    vault_dir = _require_safe_path(vault, "vault")
    database = _require_safe_path(index_path, "index")
    manifest_file = _require_safe_path(manifest_path, "manifest")
    if vault_dir == database or vault_dir in database.parents or database in vault_dir.parents:
        raise ReplicaBoundaryError("vault and index paths overlap")
    try:
        manifest = load_manifest(manifest_file)
    except ManifestError as exc:
        raise ReplicaBoundaryError(str(exc)) from exc

    settings = load_settings(
        vault=vault_dir,
        index_path=database,
        config_path=config_path,
        apply_env_paths=False,
    )
    context = OutputContext.from_vault(vault_dir)
    try:
        connection = connect_readonly(database, context)
    except (ValueError, OSError) as exc:
        raise ReplicaBoundaryError(f"refusing to open index: {exc}") from exc

    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            connection.close()
            raise ReplicaBoundaryError("index integrity_check failed")
        meta = {
            row["key"]: row["value"]
            for row in connection.execute("SELECT key, value FROM meta")
        }
        if meta.get("replica_build_verified") != "1":
            connection.close()
            raise ReplicaBoundaryError("index is not a verified restricted replica")
        if meta.get("replica_manifest_digest") != manifest.manifest_digest:
            connection.close()
            raise ReplicaBoundaryError("index manifest digest does not match supplied manifest")
        rows = connection.execute("SELECT path, content_sha256 FROM documents").fetchall()
        indexed = {row["path"] for row in rows}
        if indexed != manifest.approved_paths:
            connection.close()
            raise ReplicaBoundaryError("indexed documents do not match manifest paths")
        for entry in manifest.entries:
            digest_row = connection.execute(
                "SELECT content_sha256 FROM documents WHERE path = ?",
                (entry.path,),
            ).fetchone()
            stored = None if digest_row is None else digest_row["content_sha256"]
            if stored != entry.content_sha256:
                connection.close()
                raise ReplicaBoundaryError(
                    f"indexed digest does not match manifest for {entry.path}"
                )
    except ReplicaBoundaryError:
        raise
    except Exception:
        connection.close()
        raise

    replica = ReplicaContext(
        manifest=manifest,
        manifest_path=manifest_file,
        vault=vault_dir,
        index_path=database,
        settings=settings,
        config_path=config_path,
    )
    return settings, connection, replica
