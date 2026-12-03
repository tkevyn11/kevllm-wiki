"""Fail-closed live checks against the vault before serving indexed content.

Limitations
-----------
Checks run immediately before a result is returned. A file can still change
between that check and the client rendering the payload. The MCP process does
not hold a continuous filesystem lock. Retrieval therefore refuses content that
is already known-stale, deleted, excluded, opted out, or newly sensitive, but it
cannot freeze the vault for the lifetime of a Cursor chat turn.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from llm_wiki.knowledge.config import Settings
from llm_wiki.knowledge.parser import (
    FrontmatterError,
    content_sha256,
    normalize_text,
    parse_note,
    quality_reason,
)
from llm_wiki.knowledge.sensitive import matching_rules
from llm_wiki.knowledge.vault import (
    VaultOpenError,
    VaultPathError,
    eligible,
    open_vault_bytes,
    resolve_vault_file,
    validate_rel_path,
    vault_root,
)


@dataclass(frozen=True)
class FreshnessDecision:
    ok: bool
    reason: str | None = None
    content_sha256: str | None = None


def meta_map(connection: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in connection.execute("SELECT key, value FROM meta")}


def retrieval_gate(settings: Settings, meta: dict[str, str]) -> FreshnessDecision:
    """Block all note retrieval when the index configuration is not trustworthy."""
    from llm_wiki.knowledge.synthetic_boundary import synthetic_mode_enabled

    stored = meta.get("config_digest")
    if stored is None:
        return FreshnessDecision(False, "index_meta_missing")
    if stored != settings.config_digest:
        return FreshnessDecision(False, "config_digest_mismatch")
    if meta.get("scan_complete") == "0":
        # Incomplete scans keep unscanned rows for safety, but retrieval that
        # depends on "missing from disk means delete" is no longer reliable for
        # those trees. Status remains available; search/get_note fail closed.
        return FreshnessDecision(False, "scan_incomplete")
    if synthetic_mode_enabled():
        return FreshnessDecision(True)
    from llm_wiki.knowledge.replica_boundary import replica_context, replica_mode_enabled

    if replica_mode_enabled():
        ctx = replica_context()
        if meta.get("replica_build_verified") != "1":
            return FreshnessDecision(False, "replica_unverified")
        if meta.get("replica_manifest_digest") != ctx.manifest.manifest_digest:
            return FreshnessDecision(False, "replica_manifest_mismatch")
        return FreshnessDecision(True)
    if settings.vault is None:
        return FreshnessDecision(False, "vault_unconfigured")
    try:
        vault_root(settings.vault)
    except OSError:
        return FreshnessDecision(False, "vault_unavailable")
    return FreshnessDecision(True)


def verify_document(
    settings: Settings,
    *,
    path: str,
    expected_sha256: str,
) -> FreshnessDecision:
    """Re-read one note and confirm it is still eligible and unchanged."""
    from llm_wiki.knowledge.synthetic_boundary import (
        synthetic_mode_enabled,
        verify_embedded_note,
    )

    if synthetic_mode_enabled():
        return verify_embedded_note(
            settings,
            path=path,
            expected_sha256=expected_sha256,
        )
    from llm_wiki.knowledge.replica_boundary import replica_context, replica_mode_enabled

    if replica_mode_enabled():
        try:
            rel = validate_rel_path(path)
        except VaultPathError:
            return FreshnessDecision(False, "invalid_path")
        entry = replica_context().manifest.entry_for(rel)
        if entry is None:
            return FreshnessDecision(False, "replica_not_allowlisted")
        if entry.content_sha256 != expected_sha256:
            return FreshnessDecision(False, "replica_manifest_mismatch")
    if settings.vault is None:
        return FreshnessDecision(False, "vault_unconfigured")
    try:
        rel = validate_rel_path(path)
    except VaultPathError:
        return FreshnessDecision(False, "invalid_path")
    if not eligible(rel, settings):
        return FreshnessDecision(False, "excluded")
    try:
        root = vault_root(settings.vault)
        absolute = resolve_vault_file(root, rel)
        if not absolute.is_file():
            return FreshnessDecision(False, "deleted")
        raw, _info = open_vault_bytes(root, absolute, max_bytes=settings.max_file_bytes)
    except (VaultOpenError, OSError, VaultPathError):
        return FreshnessDecision(False, "unreadable")
    if b"\x00" in raw:
        return FreshnessDecision(False, "binary_contaminated")
    try:
        text = normalize_text(raw)
    except UnicodeDecodeError:
        return FreshnessDecision(False, "decode_error")
    reason = quality_reason(raw, text, settings.max_file_bytes)
    if reason:
        return FreshnessDecision(False, reason)
    rules = matching_rules(text)
    if rules:
        return FreshnessDecision(False, "sensitive_match")
    try:
        note = parse_note(
            rel,
            text,
            size=len(raw),
            mtime_ns=0,
            chunk_chars=settings.section_chunk_chars,
        )
    except FrontmatterError:
        return FreshnessDecision(False, "frontmatter_error")
    if note.opt_out:
        return FreshnessDecision(False, "opt_out")
    digest = content_sha256(text)
    if digest != expected_sha256:
        return FreshnessDecision(False, "content_changed")
    if replica_mode_enabled():
        entry = replica_context().manifest.entry_for(rel)
        if entry is None or entry.content_sha256 != digest:
            return FreshnessDecision(False, "replica_manifest_mismatch")
    return FreshnessDecision(True, content_sha256=digest)
