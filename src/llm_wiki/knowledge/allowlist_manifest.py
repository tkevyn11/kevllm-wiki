"""Versioned allowlist manifest for restricted replica builds."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llm_wiki.knowledge.vault import VaultPathError, validate_rel_path

_MANIFEST_VERSIONS = frozenset({"1", "2"})
_EXPORT_FORMAT_PLAIN = "plain-text-v1"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RECORD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_RECORD_FILE_RE = re.compile(r"^records/[a-z0-9][a-z0-9-]{0,63}\.txt$")
_SENSITIVITY = frozenset(
    {
        "educational-synthetic",
        "educational-public",
        "educational-internal",
    }
)


class ManifestError(ValueError):
    """The manifest file is missing required fields or fails policy checks."""


@dataclass(frozen=True)
class ManifestEntry:
    path: str
    content_sha256: str
    sensitivity: str
    approval_status: str
    source_revision: str | None = None
    record_id: str | None = None
    record_file: str | None = None
    title: str | None = None
    source_reference: str | None = None


@dataclass(frozen=True)
class AllowlistManifest:
    manifest_version: str
    manifest_id: str
    source_revision: str
    approval_status: str
    approval_record: str
    created_at: str
    deny_by_default: bool
    allow_embedded_assets: bool
    allow_external_links: bool
    require_content_digest_match: bool
    entries: tuple[ManifestEntry, ...]
    manifest_digest: str
    export_format: str | None = None

    @property
    def approved_paths(self) -> frozenset[str]:
        return frozenset(entry.path for entry in self.entries)

    @property
    def is_plain_text_export(self) -> bool:
        return self.manifest_version == "2" and self.export_format == _EXPORT_FORMAT_PLAIN

    def entry_for(self, path: str) -> ManifestEntry | None:
        for item in self.entries:
            if item.path == path:
                return item
        return None


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{key} must be a non-empty string")
    return value.strip()


def _canonical_digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _load_policy(data: dict[str, Any]) -> tuple[bool, bool, bool, bool]:
    policy = data.get("policy")
    if not isinstance(policy, dict):
        raise ManifestError("policy must be an object")
    required_policy = (
        "deny_by_default",
        "allow_embedded_assets",
        "allow_external_links",
        "require_content_digest_match",
    )
    for key in required_policy:
        if key not in policy:
            raise ManifestError(f"policy.{key} is required")
    deny_by_default = policy["deny_by_default"]
    if deny_by_default is not True:
        raise ManifestError("policy.deny_by_default must be true")
    allow_embedded_assets = policy["allow_embedded_assets"]
    if not isinstance(allow_embedded_assets, bool):
        raise ManifestError("policy.allow_embedded_assets must be a boolean")
    allow_external_links = policy["allow_external_links"]
    if not isinstance(allow_external_links, bool):
        raise ManifestError("policy.allow_external_links must be a boolean")
    require_digest = policy["require_content_digest_match"]
    if require_digest is not True:
        raise ManifestError("policy.require_content_digest_match must be true")
    return True, allow_embedded_assets, allow_external_links, True


def _parse_entries_v1(raw_entries: list[Any]) -> list[ManifestEntry]:
    entries: list[ManifestEntry] = []
    seen_paths: set[str] = set()
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise ManifestError(f"entries[{index}] must be an object")
        rel = _require_str(item, "path")
        try:
            rel = validate_rel_path(rel)
        except VaultPathError as exc:
            raise ManifestError(f"entries[{index}].path invalid: {exc}") from exc
        if not rel.endswith(".md"):
            raise ManifestError(f"entries[{index}].path must end with .md")
        if rel in seen_paths:
            raise ManifestError(f"duplicate manifest path: {rel}")
        seen_paths.add(rel)
        digest = _require_str(item, "content_sha256").lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ManifestError(f"entries[{index}].content_sha256 must be lowercase sha256")
        sensitivity = _require_str(item, "sensitivity")
        if sensitivity not in _SENSITIVITY:
            raise ManifestError(f"entries[{index}].sensitivity is not allowed")
        entry_status = _require_str(item, "approval_status")
        if entry_status != "approved":
            raise ManifestError(f"entries[{index}] is not approved")
        entry_revision = item.get("source_revision")
        if entry_revision is not None and not isinstance(entry_revision, str):
            raise ManifestError(f"entries[{index}].source_revision must be a string")
        entries.append(
            ManifestEntry(
                path=rel,
                content_sha256=digest,
                sensitivity=sensitivity,
                approval_status=entry_status,
                source_revision=entry_revision,
            )
        )
    return entries


def _parse_entries_v2(raw_entries: list[Any]) -> list[ManifestEntry]:
    entries: list[ManifestEntry] = []
    seen_paths: set[str] = set()
    seen_record_files: set[str] = set()
    seen_record_ids: set[str] = set()
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise ManifestError(f"entries[{index}] must be an object")
        rel = _require_str(item, "path")
        try:
            rel = validate_rel_path(rel)
        except VaultPathError as exc:
            raise ManifestError(f"entries[{index}].path invalid: {exc}") from exc
        if not rel.endswith(".md"):
            raise ManifestError(f"entries[{index}].path must end with .md")
        if rel in seen_paths:
            raise ManifestError(f"duplicate manifest path: {rel}")
        seen_paths.add(rel)
        record_id = _require_str(item, "record_id")
        if not _RECORD_ID_RE.fullmatch(record_id):
            raise ManifestError(f"entries[{index}].record_id is invalid")
        if record_id in seen_record_ids:
            raise ManifestError(f"duplicate record_id: {record_id}")
        seen_record_ids.add(record_id)
        record_file = _require_str(item, "record_file")
        try:
            record_file = validate_rel_path(record_file)
        except VaultPathError as exc:
            raise ManifestError(f"entries[{index}].record_file invalid: {exc}") from exc
        if not _RECORD_FILE_RE.fullmatch(record_file):
            raise ManifestError(f"entries[{index}].record_file must match records/<id>.txt")
        expected_name = f"records/{record_id}.txt"
        if record_file != expected_name:
            raise ManifestError(f"entries[{index}].record_file must be {expected_name}")
        if record_file in seen_record_files:
            raise ManifestError(f"duplicate record_file: {record_file}")
        seen_record_files.add(record_file)
        title = _require_str(item, "title")
        if "\n" in title or "\r" in title:
            raise ManifestError(f"entries[{index}].title must not contain newlines")
        source_reference = _require_str(item, "source_reference")
        if "\n" in source_reference or "\r" in source_reference:
            raise ManifestError(f"entries[{index}].source_reference must not contain newlines")
        digest = _require_str(item, "content_sha256").lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ManifestError(f"entries[{index}].content_sha256 must be lowercase sha256")
        sensitivity = _require_str(item, "sensitivity")
        if sensitivity not in _SENSITIVITY:
            raise ManifestError(f"entries[{index}].sensitivity is not allowed")
        entry_status = _require_str(item, "approval_status")
        if entry_status != "approved":
            raise ManifestError(f"entries[{index}] is not approved")
        entries.append(
            ManifestEntry(
                path=rel,
                content_sha256=digest,
                sensitivity=sensitivity,
                approval_status=entry_status,
                record_id=record_id,
                record_file=record_file,
                title=title,
                source_reference=source_reference,
            )
        )
    return entries


def load_manifest(path: Path) -> AllowlistManifest:
    """Load and validate a manifest from disk. Malformed manifests fail closed."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"manifest unreadable: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError("manifest is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ManifestError("manifest root must be an object")

    version = _require_str(data, "manifest_version")
    if version not in _MANIFEST_VERSIONS:
        raise ManifestError(f"unsupported manifest_version: {version}")

    manifest_id = _require_str(data, "manifest_id")
    source_revision = _require_str(data, "source_revision")
    approval_status = _require_str(data, "approval_status")
    if approval_status != "approved":
        raise ManifestError("manifest approval_status must be approved")
    approval_record = _require_str(data, "approval_record")
    created_at = _require_str(data, "created_at")

    _, allow_embedded_assets, allow_external_links, _ = _load_policy(data)

    export_format: str | None = None
    if version == "2":
        export_format = _require_str(data, "export_format")
        if export_format != _EXPORT_FORMAT_PLAIN:
            raise ManifestError(f"unsupported export_format: {export_format}")

    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ManifestError("entries must be a non-empty array")

    if version == "1":
        entries = _parse_entries_v1(raw_entries)
    else:
        entries = _parse_entries_v2(raw_entries)

    canonical: dict[str, Any] = {
        "manifest_version": version,
        "manifest_id": manifest_id,
        "source_revision": source_revision,
        "approval_status": approval_status,
        "approval_record": approval_record,
        "created_at": created_at,
        "policy": {
            "deny_by_default": True,
            "allow_embedded_assets": allow_embedded_assets,
            "allow_external_links": allow_external_links,
            "require_content_digest_match": True,
        },
        "entries": [],
    }
    if version == "2":
        canonical["export_format"] = export_format
        canonical["entries"] = [
            {
                "record_id": item.record_id,
                "path": item.path,
                "record_file": item.record_file,
                "title": item.title,
                "content_sha256": item.content_sha256,
                "source_reference": item.source_reference,
                "sensitivity": item.sensitivity,
                "approval_status": item.approval_status,
            }
            for item in entries
        ]
    else:
        canonical["entries"] = [
            {
                "path": item.path,
                "content_sha256": item.content_sha256,
                "sensitivity": item.sensitivity,
                "approval_status": item.approval_status,
                **({"source_revision": item.source_revision} if item.source_revision else {}),
            }
            for item in entries
        ]
    digest = _canonical_digest(canonical)
    return AllowlistManifest(
        manifest_version=version,
        manifest_id=manifest_id,
        source_revision=source_revision,
        approval_status=approval_status,
        approval_record=approval_record,
        created_at=created_at,
        deny_by_default=True,
        allow_embedded_assets=allow_embedded_assets,
        allow_external_links=allow_external_links,
        require_content_digest_match=True,
        entries=tuple(entries),
        manifest_digest=digest,
        export_format=export_format,
    )
