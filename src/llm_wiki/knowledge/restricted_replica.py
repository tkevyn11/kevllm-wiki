"""Build a disposable allowlisted vault replica and verify its index.

Application-level path checks do not replace OS-level isolation against
malicious same-user processes. A concurrent adversary with write access to the
export tree can still race between validation and a later read.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from llm_wiki.knowledge.allowlist_manifest import AllowlistManifest, ManifestEntry, ManifestError, load_manifest
from llm_wiki.knowledge.config import Settings, load_settings
from llm_wiki.knowledge.index_store import (
    IndexIntegrityError,
    _set_meta,
    assert_fts_capabilities,
    connect_writable,
    index_vault,
    verify_integrity,
)
from llm_wiki.knowledge.output_guard import OutputContext, manual_index_set, preflight_outputs
from llm_wiki.knowledge.parser import content_sha256, normalize_text
from llm_wiki.knowledge.replica_build_staging import (
    ReplicaBuildStaging,
    ReplicaBuildStagingError,
)
from llm_wiki.knowledge.protected_roots import path_under_protected_root
from llm_wiki.knowledge.vault import (
    _classify_path,
    validate_rel_path,
)

_ASSET_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".svg"})
_MAX_RECORD_BYTES = 10_000_000
_TEMPLATE_CREATED = "2026-01-01"
_TEMPLATE_UPDATED = "2026-01-02"


class ReplicaBuildError(ValueError):
    """Replica build refused or could not be verified."""


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for child in path.iterdir():
        if child.is_dir():
            _remove_tree(child)
        else:
            child.unlink()
    path.rmdir()


@dataclass(frozen=True)
class ReplicaBuildResult:
    manifest: AllowlistManifest
    replica_root: Path
    database: Path
    copied_paths: tuple[str, ...]
    indexed_documents: int
    verified: bool


def _require_directory(path: Path, label: str) -> Path:
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ReplicaBuildError(f"{label} does not exist") from exc
    if not resolved.is_dir():
        raise ReplicaBuildError(f"{label} is not a directory")
    if path_under_protected_root(resolved):
        raise ReplicaBuildError(f"{label} is under a protected root")
    return resolved


def _require_new_output(path: Path, label: str) -> Path:
    if path.exists():
        raise ReplicaBuildError(f"{label} already exists; use a fresh directory")
    parent = path.parent.resolve()
    if path_under_protected_root(parent):
        raise ReplicaBuildError(f"{label} parent is under a protected root")
    parent.mkdir(parents=True, exist_ok=True)
    return path


def _require_safe_database(path: Path) -> Path:
    candidate = path.resolve(strict=False)
    if path_under_protected_root(candidate) or path_under_protected_root(candidate.parent):
        raise ReplicaBuildError("database path is under a protected root")
    return candidate


def _resolve_under(root: Path, rel: str) -> Path:
    rel_path = validate_rel_path(rel)
    candidate = (root / rel_path).resolve()
    if not _is_same_or_under(candidate, root):
        raise ReplicaBuildError(f"path escapes export root: {rel}")
    return candidate


def _is_same_or_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return path == root


def _yaml_double_quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _synthesize_vault_note(entry: ManifestEntry, body: str) -> bytes:
    if not entry.record_id or not entry.title or entry.source_reference is None:
        raise ReplicaBuildError("plain-text manifest entry is incomplete")
    text = (
        f"---\n"
        f"id: {entry.record_id}\n"
        f'title: "{_yaml_double_quoted(entry.title)}"\n'
        f"type: concept\n"
        f'created: "{_TEMPLATE_CREATED}"\n'
        f'updated: "{_TEMPLATE_UPDATED}"\n'
        f"status: review\n"
        f"kevbrain_plain_text: true\n"
        f"tags:\n"
        f"  - synthetic\n"
        f"sources:\n"
        f'  - "{_yaml_double_quoted(entry.source_reference)}"\n'
        f"---\n\n"
        f"{body}"
    )
    return text.encode("utf-8")


def _validate_plain_record(raw: bytes, record_file: str) -> str:
    if b"\x00" in raw:
        raise ReplicaBuildError(f"NUL byte refused in {record_file}")
    if not raw:
        raise ReplicaBuildError(f"empty record refused: {record_file}")
    if len(raw) > _MAX_RECORD_BYTES:
        raise ReplicaBuildError(f"record too large: {record_file}")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReplicaBuildError(f"record is not valid UTF-8: {record_file}") from exc


def _read_plain_text_record(export_root: Path, record_file: str) -> str:
    target = _resolve_under(export_root, record_file)
    if not target.is_file():
        raise ReplicaBuildError(f"approved record missing from export: {record_file}")
    status, error = _classify_path(target)
    if status == "reparse":
        raise ReplicaBuildError(f"reparse point refused: {record_file}")
    if status == "error":
        raise ReplicaBuildError(f"cannot classify record file: {record_file}: {error}")
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise ReplicaBuildError(f"cannot read record file: {record_file}: {exc}") from exc
    return _validate_plain_record(raw, record_file)


def _scan_plain_text_export(export_root: Path, manifest: AllowlistManifest) -> None:
    approved_records = {
        entry.record_file for entry in manifest.entries if entry.record_file
    }
    for dirpath, dirnames, filenames in os.walk(export_root):
        for name in list(dirnames):
            if name.startswith(".") or name in {".obsidian", ".git", ".trash"}:
                rel = _relative_posix(export_root, Path(dirpath) / name)
                raise ReplicaBuildError(f"hidden export directory refused: {rel}")
        for name in filenames:
            rel = _relative_posix(export_root, Path(dirpath) / name)
            suffix = Path(name).suffix.lower()
            if suffix == ".md":
                raise ReplicaBuildError(f"markdown export refused: {rel}")
            if suffix == ".txt":
                if rel not in approved_records:
                    raise ReplicaBuildError(f"unapproved record in export: {rel}")
                continue
            if suffix in _ASSET_SUFFIXES:
                raise ReplicaBuildError(f"unsupported asset refused: {rel}")
            if name == "manifest.json":
                continue
            raise ReplicaBuildError(f"unexpected file in export: {rel}")


def _relative_posix(root: Path, path: Path) -> str:
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    return validate_rel_path(rel)


def _stamp_replica_meta(database: Path, vault: Path, manifest: AllowlistManifest) -> None:
    context = OutputContext.from_vault(vault)
    preflight_outputs(context, manual_index_set(database))
    connection = connect_writable(database, context)
    try:
        with connection:
            verify_integrity(connection)
            _set_meta(connection, "replica_manifest_id", manifest.manifest_id)
            _set_meta(connection, "replica_manifest_digest", manifest.manifest_digest)
            _set_meta(connection, "replica_source_revision", manifest.source_revision)
            _set_meta(connection, "replica_build_verified", "1")
            _set_meta(connection, "replica_approval_record", manifest.approval_record)
            _set_meta(connection, "replica_export_format", manifest.export_format or "")
    finally:
        connection.close()


def _verify_index_matches_manifest(database: Path, vault: Path, manifest: AllowlistManifest) -> int:
    context = OutputContext.from_vault(vault)
    connection = connect_writable(database, context)
    try:
        verify_integrity(connection)
        meta = {
            row["key"]: row["value"]
            for row in connection.execute("SELECT key, value FROM meta")
        }
        if meta.get("replica_build_verified") != "1":
            raise ReplicaBuildError("replica metadata stamp missing")
        if meta.get("replica_manifest_digest") != manifest.manifest_digest:
            raise ReplicaBuildError("replica manifest digest mismatch in index")
        rows = connection.execute("SELECT path, content_sha256 FROM documents ORDER BY path").fetchall()
        indexed = {row["path"]: row["content_sha256"] for row in rows}
        if set(indexed) != manifest.approved_paths:
            missing = manifest.approved_paths - set(indexed)
            extra = set(indexed) - manifest.approved_paths
            raise ReplicaBuildError(
                f"indexed paths do not match manifest (missing={sorted(missing)}, extra={sorted(extra)})"
            )
        for entry in manifest.entries:
            digest = indexed.get(entry.path)
            if digest != entry.content_sha256:
                raise ReplicaBuildError(f"indexed digest mismatch for {entry.path}")
        return len(indexed)
    except IndexIntegrityError as exc:
        raise ReplicaBuildError(f"index integrity failed: {exc}") from exc
    finally:
        connection.close()


def _require_plain_text_manifest(manifest: AllowlistManifest) -> None:
    if not manifest.is_plain_text_export:
        raise ReplicaBuildError(
            "restricted replica requires manifest_version 2 with export_format plain-text-v1"
        )


def build_restricted_replica(
    *,
    export_dir: Path,
    manifest_path: Path,
    replica_root: Path,
    database: Path,
    config_path: Path | None = None,
    rebuild: bool = True,
) -> ReplicaBuildResult:
    """Import approved plain-text records, index them, and verify the replica."""
    assert_fts_capabilities()
    export_root = _require_directory(export_dir, "export_dir")
    try:
        manifest = load_manifest(manifest_path)
    except ManifestError as exc:
        raise ReplicaBuildError(str(exc)) from exc
    _require_plain_text_manifest(manifest)
    replica_path = _require_new_output(replica_root, "replica_root")
    resolved_replica = replica_path.resolve()
    resolved_export = export_root.resolve()
    resolved_database_parent = database.resolve().parent
    database = _require_safe_database(database)
    try:
        ReplicaBuildStaging.assert_sqlite_family_absent(database)
    except ReplicaBuildStagingError as exc:
        raise ReplicaBuildError(str(exc)) from exc
    if _is_same_or_under(resolved_database_parent, resolved_export):
        raise ReplicaBuildError("database must not live inside export_dir")
    if _is_same_or_under(resolved_replica, resolved_export):
        raise ReplicaBuildError("replica_root must not live inside export_dir")
    if _is_same_or_under(database.resolve(), resolved_export):
        raise ReplicaBuildError("database must not live inside export_dir")
    if _is_same_or_under(database.resolve(), resolved_replica):
        raise ReplicaBuildError("database must not live inside replica_root")

    _scan_plain_text_export(export_root, manifest)

    staging = ReplicaBuildStaging()
    copied: list[str] = []
    indexed_count = 0
    try:
        for entry in manifest.entries:
            body = _read_plain_text_record(export_root, entry.record_file or "")
            synthesized = _synthesize_vault_note(entry, body)
            digest = content_sha256(normalize_text(synthesized))
            if digest != entry.content_sha256:
                raise ReplicaBuildError(f"content digest mismatch for {entry.path}")
            destination = replica_path / entry.path.replace("/", os.sep)
            try:
                staging.mkdir_tracked(replica_path, destination.parent)
            except ReplicaBuildStagingError as exc:
                raise ReplicaBuildError(str(exc)) from exc
            staging.record_target_file(destination)
            destination.write_bytes(synthesized)
            staging.record_file(destination)
            copied.append(entry.path)

        for sqlite_path in (
            database,
            database.with_name(database.name + "-wal"),
            database.with_name(database.name + "-shm"),
            database.with_name(database.name + "-journal"),
        ):
            staging.record_target_file(sqlite_path)

        settings: Settings = load_settings(
            vault=replica_path,
            index_path=database,
            config_path=config_path,
            apply_env_paths=False,
        )
        try:
            stats = index_vault(
                replica_path,
                database,
                rebuild=rebuild,
                settings=settings,
                config_path=config_path,
            )
        except (OSError, ValueError) as exc:
            raise ReplicaBuildError(f"index build failed: {exc}") from exc

        for sibling in (
            database,
            database.with_name(database.name + "-wal"),
            database.with_name(database.name + "-shm"),
        ):
            staging.record_file(sibling)

        _stamp_replica_meta(database, replica_path, manifest)
        indexed_count = _verify_index_matches_manifest(database, replica_path, manifest)

        if stats.get("documents", 0) != indexed_count:
            raise ReplicaBuildError("index statistics do not match verified document count")
    except Exception as exc:
        staging.rollback()
        if isinstance(exc, ReplicaBuildError):
            raise
        raise ReplicaBuildError(f"replica build failed: {exc}") from exc

    return ReplicaBuildResult(
        manifest=manifest,
        replica_root=replica_path,
        database=database,
        copied_paths=tuple(copied),
        indexed_documents=indexed_count,
        verified=True,
    )


def build_restricted_replica_disposable(
    *,
    export_dir: Path,
    manifest_path: Path,
    work_parent: Path,
    config_path: Path | None = None,
) -> ReplicaBuildResult:
    """Build inside a fresh subdirectory of work_parent and return paths."""
    work_parent = work_parent.resolve()
    if path_under_protected_root(work_parent):
        raise ReplicaBuildError("work_parent is under a protected root")
    work_parent.mkdir(parents=True, exist_ok=True)
    stamp = tempfile.mkdtemp(prefix="m3-replica-", dir=work_parent)
    root = Path(stamp)
    return build_restricted_replica(
        export_dir=export_dir,
        manifest_path=manifest_path,
        replica_root=root / "vault",
        database=root / "index" / "replica.sqlite",
        config_path=config_path,
        rebuild=True,
    )
