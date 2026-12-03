"""Built-in synthetic demonstration index.

``--synthetic`` serves this fixed corpus from an in-memory SQLite database.
The caller cannot name a directory, a database file, or an enrollment token.
Environment variables and the production vault are not consulted.

This is a demonstration mode. It does not isolate the process from another
program running as the same user. That requires an OS sandbox and is outside
this milestone.
"""

from __future__ import annotations

import sqlite3

from llm_wiki.knowledge.config import Settings
from llm_wiki.knowledge.freshness import FreshnessDecision
from llm_wiki.knowledge.index_store import (
    SCHEMA_VERSION,
    _insert_document,
    _set_meta,
    init_schema,
    verify_integrity,
)
from llm_wiki.knowledge.parser import (
    FrontmatterError,
    content_sha256,
    normalize_text,
    parse_note,
    quality_reason,
    resolve_links,
)
from llm_wiki.knowledge.sensitive import matching_rules
from llm_wiki.knowledge.vault import VaultPathError, eligible, validate_rel_path

_ZEBRA = """---
id: zebra
title: Zebra
type: concept
created: "2026-01-01"
updated: "2026-01-02"
status: review
tags:
  - demo
sources:
  - fixture
---

uniquezebra appears only here.
"""

_VASCULAR = """---
id: sah
title: Subarachnoid haemorrhage
type: concept
created: "2026-01-01"
updated: "2026-01-02"
status: review
tags:
  - neurosurgery
  - vascular
sources:
  - fixture
---

Subarachnoid haemorrhage is managed urgently.
"""

# Relative path, markdown text. Both paths are inside the packaged include rules.
CORPUS: tuple[tuple[str, str], ...] = (
    ("20-knowledge/zebra.md", _ZEBRA),
    ("20-knowledge/neurosurgery/vascular/sah.md", _VASCULAR),
)
_BY_PATH = dict(CORPUS)

_ENABLED = False


def enable_synthetic_mode() -> None:
    global _ENABLED
    _ENABLED = True


def disable_synthetic_mode() -> None:
    global _ENABLED
    _ENABLED = False


def synthetic_mode_enabled() -> bool:
    return _ENABLED


def embedded_note(rel: str) -> str | None:
    """Markdown for one built-in note, or None when the path is not in the corpus."""
    return _BY_PATH.get(rel)


def open_synthetic_index(settings: Settings) -> sqlite3.Connection:
    """Build the demo FTS index in memory. No vault or database path is opened."""
    notes = []
    for rel, text in CORPUS:
        raw = text.encode("utf-8")
        normalized = normalize_text(raw)
        notes.append(
            parse_note(
                rel,
                normalized,
                size=len(raw),
                mtime_ns=0,
                chunk_chars=settings.section_chunk_chars,
            )
        )
    resolve_links(notes)
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA recursive_triggers=ON")
    init_schema(connection)
    for note in notes:
        _insert_document(connection, note)
    verify_integrity(connection)
    _set_meta(connection, "schema_version", SCHEMA_VERSION)
    _set_meta(connection, "index_updated_at", "2026-01-01T00:00:00+00:00")
    _set_meta(connection, "config_digest", settings.config_digest)
    _set_meta(connection, "scan_complete", "1")
    _set_meta(connection, "scan_failures", "[]")
    connection.commit()
    connection.execute("PRAGMA query_only=ON")
    return connection


def verify_embedded_note(
    settings: Settings,
    *,
    path: str,
    expected_sha256: str,
) -> FreshnessDecision:
    """Check one built-in note. This does not read the filesystem."""
    try:
        rel = validate_rel_path(path)
    except VaultPathError:
        return FreshnessDecision(False, "invalid_path")
    if not eligible(rel, settings):
        return FreshnessDecision(False, "excluded")
    text = embedded_note(rel)
    if text is None:
        return FreshnessDecision(False, "deleted")
    raw = text.encode("utf-8")
    try:
        normalized = normalize_text(raw)
    except UnicodeDecodeError:
        return FreshnessDecision(False, "decode_error")
    reason = quality_reason(raw, normalized, settings.max_file_bytes)
    if reason:
        return FreshnessDecision(False, reason)
    if matching_rules(normalized):
        return FreshnessDecision(False, "sensitive_match")
    try:
        note = parse_note(
            rel,
            normalized,
            size=len(raw),
            mtime_ns=0,
            chunk_chars=settings.section_chunk_chars,
        )
    except FrontmatterError:
        return FreshnessDecision(False, "frontmatter_error")
    if note.opt_out:
        return FreshnessDecision(False, "opt_out")
    digest = content_sha256(normalized)
    if digest != expected_sha256:
        return FreshnessDecision(False, "content_changed")
    return FreshnessDecision(True, content_sha256=digest)


def synthetic_staleness(connection: sqlite3.Connection) -> tuple[int, int, list[dict], list[dict]]:
    """Compare the in-memory rows with the built-in corpus. No directory is scanned."""
    rows = {
        row["path"]: row["content_sha256"]
        for row in connection.execute("SELECT path, content_sha256 FROM documents")
    }
    details: list[dict] = []
    for rel, text in CORPUS:
        digest = content_sha256(normalize_text(text.encode("utf-8")))
        stored = rows.get(rel)
        if stored is None:
            details.append({"path": rel, "reason": "not_indexed"})
        elif stored != digest:
            details.append({"path": rel, "reason": "content_changed"})
    known = set(_BY_PATH)
    for rel in rows:
        if rel not in known:
            details.append({"path": rel, "reason": "deleted"})
    return len(details), len(CORPUS), details, []
