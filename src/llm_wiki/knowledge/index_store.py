"""SQLite FTS5 index. The only writer of the generated database.

Index rebuild and disposal
--------------------------
`llm-wiki index` rebuilds the database in place. Deleting `*.sqlite`,
`*.sqlite-wal`, and `*.sqlite-shm` removes the local search cache so the next
index run starts empty. That is ordinary filesystem deletion, not secure
erasure: copies may remain in backups, cloud sync, undelete areas, or the
pagefile. Treat retired index files as private data and dispose of media with
your usual secure-wipe process when that matters.

Read-only MCP opens use `mode=ro` and `PRAGMA query_only=ON`. Writers finish
with `wal_checkpoint(TRUNCATE)` so a later reader usually does not create WAL
or SHM sidecars. Concurrent indexing while a reader is open can still leave
sidecars owned by the writer. This package does not set `immutable=1`, because
that URI flag has not been validated against a live concurrent indexer.

Both filesystem connect functions take a required ``OutputContext`` and
preflight the database, its three sidecars, and missing parents before
``sqlite3.connect``. Existing files are opened without truncation (``O_RDWR``
for the writer, ``O_RDONLY`` for the reader), their handles are checked, and
the descriptor is closed. SQLite then opens the path with its own flags: that
check-to-connect interval is a documented residual race, and SQLite may create
a missing sidecar after connect. ``assert_fts_capabilities`` and the synthetic
demonstration index use ``":memory:"``. Filesystem connects are the guarded
functions above.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

from llm_wiki.knowledge.config import Settings, load_settings
from llm_wiki.knowledge.output_guard import (
    OutputContext,
    PlannedPath,
    PreflightResult,
    SlotKind,
    canonical_database_path,
    database_connect_set,
    ensure_directory,
    open_checked,
    preflight_outputs,
    require_context,
)
from llm_wiki.knowledge.parser import (
    FrontmatterError,
    ParsedNote,
    folded_text,
    normalize_text,
    parse_note,
    quality_reason,
    resolve_links,
    search_text,
)
from llm_wiki.knowledge.sensitive import matching_rules
from llm_wiki.knowledge.vault import (
    VaultOpenError,
    open_vault_bytes,
    path_key,
    scan_markdown,
    vault_root,
)

SCHEMA_VERSION = "1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    path_key TEXT NOT NULL UNIQUE,
    note_id TEXT NOT NULL,
    title TEXT NOT NULL,
    type TEXT,
    status TEXT,
    domain TEXT NOT NULL,
    subdomain TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    frontmatter_json TEXT NOT NULL,
    migration_batch TEXT,
    body TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    content_sha256 TEXT NOT NULL,
    created TEXT,
    updated TEXT
);

CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    heading_path TEXT NOT NULL,
    anchor TEXT NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    title_search TEXT NOT NULL,
    heading_search TEXT NOT NULL,
    tags_search TEXT NOT NULL,
    text_search TEXT NOT NULL,
    text_norm TEXT NOT NULL,
    text_display TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tags (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tag TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target TEXT NOT NULL,
    heading TEXT,
    alias TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    resolved_path TEXT,
    candidates_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skipped (
    path TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    rule TEXT
);

CREATE TABLE IF NOT EXISTS renames (
    id INTEGER PRIMARY KEY,
    old_path TEXT NOT NULL,
    new_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    renamed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_note_id ON documents(note_id);
CREATE INDEX IF NOT EXISTS idx_documents_domain ON documents(domain);
CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
CREATE INDEX IF NOT EXISTS idx_tags_tag ON tags(tag);
CREATE INDEX IF NOT EXISTS idx_sections_document ON sections(document_id);
"""

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
    title_search,
    heading_search,
    tags_search,
    text_search,
    content='sections',
    content_rowid='id',
    tokenize="porter unicode61 remove_diacritics 2"
);

CREATE VIRTUAL TABLE IF NOT EXISTS sections_tri USING fts5(
    text_norm,
    content='sections',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS sections_ai AFTER INSERT ON sections BEGIN
    INSERT INTO sections_fts(rowid, title_search, heading_search, tags_search, text_search)
    VALUES (new.id, new.title_search, new.heading_search, new.tags_search, new.text_search);
    INSERT INTO sections_tri(rowid, text_norm)
    VALUES (new.id, new.text_norm);
END;

CREATE TRIGGER IF NOT EXISTS sections_ad AFTER DELETE ON sections BEGIN
    INSERT INTO sections_fts(sections_fts, rowid, title_search, heading_search, tags_search, text_search)
    VALUES ('delete', old.id, old.title_search, old.heading_search, old.tags_search, old.text_search);
    INSERT INTO sections_tri(sections_tri, rowid, text_norm)
    VALUES ('delete', old.id, old.text_norm);
END;

CREATE TRIGGER IF NOT EXISTS sections_au AFTER UPDATE ON sections BEGIN
    INSERT INTO sections_fts(sections_fts, rowid, title_search, heading_search, tags_search, text_search)
    VALUES ('delete', old.id, old.title_search, old.heading_search, old.tags_search, old.text_search);
    INSERT INTO sections_fts(rowid, title_search, heading_search, tags_search, text_search)
    VALUES (new.id, new.title_search, new.heading_search, new.tags_search, new.text_search);
    INSERT INTO sections_tri(sections_tri, rowid, text_norm)
    VALUES ('delete', old.id, old.text_norm);
    INSERT INTO sections_tri(rowid, text_norm)
    VALUES (new.id, new.text_norm);
END;
"""


class FtsCapabilityError(RuntimeError):
    """The installed SQLite build cannot create the required FTS5 indexes."""


class IndexIntegrityError(RuntimeError):
    pass


def assert_fts_capabilities() -> dict:
    """Fail clearly when Porter or trigram support is missing."""
    connection = sqlite3.connect(":memory:")
    version = sqlite3.sqlite_version
    try:
        try:
            connection.execute(
                "CREATE VIRTUAL TABLE probe_porter USING fts5("
                "x, tokenize='porter unicode61 remove_diacritics 2')"
            )
        except sqlite3.OperationalError as exc:
            raise FtsCapabilityError(
                f"SQLite {version} is missing the FTS5 porter unicode61 tokenizer: {exc}"
            ) from exc
        try:
            connection.execute("CREATE VIRTUAL TABLE probe_trigram USING fts5(x, tokenize='trigram')")
        except sqlite3.OperationalError as exc:
            raise FtsCapabilityError(
                f"SQLite {version} is missing the FTS5 trigram tokenizer: {exc}"
            ) from exc
    finally:
        connection.close()
    return {"sqlite_version": version, "tokenizers": ["porter unicode61", "trigram"]}


def sqlite_readonly_uri(path: Path) -> str:
    posix = path.resolve().as_posix()
    return "file:///" + urllib.parse.quote(posix, safe="/:") + "?mode=ro"


def _check_existing(
    context: OutputContext,
    planned: tuple[PlannedPath, ...],
    preflight: PreflightResult,
    *,
    access: str,
) -> None:
    """Open each existing database-family file without truncating, check it, close it.

    Readonly sidecar opens omit the preflight identity match. A concurrent
    writer may replace ``-wal``/``-shm`` after preflight; the opened handle is
    still validated outside the vault. The database file itself keeps the
    identity match. Writer opens keep the full match for every slot. This
    check and the later SQLite connect are not one snapshot.
    """
    for item in planned:
        if item.kind == SlotKind.DIRECTORY:
            continue
        if not preflight.get(item.path).existed:
            continue
        use_preflight = preflight
        if access == "readonly" and item.kind == SlotKind.SIDECAR:
            use_preflight = None
        try:
            fd = open_checked(
                context,
                item.path,
                access=access,
                preflight=use_preflight,
                planned_kind=item.kind,
            )
        except FileNotFoundError:
            # Sidecar vanished between preflight and open (concurrent writer).
            if access == "readonly" and item.kind == SlotKind.SIDECAR:
                continue
            raise ValueError("refusing to open an unverifiable index file")
        except OSError as exc:
            raise ValueError("refusing to open an unverifiable index file") from exc
        os.close(fd)


def connect_writable(path: Path, context: OutputContext) -> sqlite3.Connection:
    ctx = require_context(context)
    planned = database_connect_set(path, writable=True)
    preflight = preflight_outputs(ctx, planned)
    canonical = canonical_database_path(path)
    ensure_directory(ctx, canonical.parent, preflight=preflight)
    _check_existing(ctx, planned, preflight, access="rwlock")
    connection = sqlite3.connect(canonical, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA recursive_triggers=ON")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA journal_mode=WAL")
    return connection


def connect_readonly(path: Path, context: OutputContext) -> sqlite3.Connection:
    ctx = require_context(context)
    planned = database_connect_set(path, writable=False)
    preflight = preflight_outputs(ctx, planned, optional_readonly_sidecars=True)
    canonical = canonical_database_path(path)
    if not canonical.is_file():
        raise FileNotFoundError(path)
    # O_RDONLY only: a 0o444 database or sidecar passes, and nothing is chmodded.
    _check_existing(ctx, planned, preflight, access="readonly")
    connection = sqlite3.connect(sqlite_readonly_uri(canonical), uri=True, timeout=30)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def probe_readonly_index(connection: sqlite3.Connection) -> None:
    """Check the index schema without reading note bodies or modifying the file."""
    names = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    required = {"documents", "sections", "tags", "links", "skipped",
                "renames", "meta", "sections_fts", "sections_tri"}
    if not required.issubset(names):
        raise IndexIntegrityError("index schema is incomplete")
    version = connection.execute(
        "SELECT value FROM meta WHERE key='schema_version'"
    ).fetchone()
    if version is None or version[0] != SCHEMA_VERSION:
        raise IndexIntegrityError("index schema version is unsupported")


def init_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(_SCHEMA)
    connection.executescript(_FTS)


def _set_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def verify_integrity(connection: sqlite3.Connection) -> None:
    for table in ("sections_fts", "sections_tri"):
        try:
            row = connection.execute(
                f"INSERT INTO {table}({table}, rank) VALUES('integrity-check', 1)"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise IndexIntegrityError(f"{table} integrity-check failed: {exc}") from exc
        if row is not None and row[0] != "ok":
            raise IndexIntegrityError(f"{table} integrity-check returned {row[0]!r}")
    counts = {
        name: connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        for name in ("sections", "sections_fts", "sections_tri")
    }
    if len(set(counts.values())) != 1:
        raise IndexIntegrityError(f"FTS row counts diverged: {counts}")


def rebuild_fts(connection: sqlite3.Connection) -> None:
    connection.execute("INSERT INTO sections_fts(sections_fts) VALUES('rebuild')")
    connection.execute("INSERT INTO sections_tri(sections_tri) VALUES('rebuild')")


def _delete_document(connection: sqlite3.Connection, document_id: int) -> None:
    # Delete sections explicitly so the FTS triggers observe every removal.
    connection.execute("DELETE FROM sections WHERE document_id = ?", (document_id,))
    connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))


def _insert_document(connection: sqlite3.Connection, note: ParsedNote) -> int:
    created = note.frontmatter.get("created")
    updated = note.frontmatter.get("updated")
    cursor = connection.execute(
        """
        INSERT INTO documents (
            path, path_key, note_id, title, type, status, domain, subdomain,
            tags_json, aliases_json, sources_json, frontmatter_json, migration_batch,
            body, size, mtime_ns, content_sha256, created, updated
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            note.rel,
            path_key(note.rel),
            note.note_id,
            note.title,
            note.note_type,
            note.status,
            note.domain,
            note.subdomain,
            json.dumps(note.tags, ensure_ascii=False),
            json.dumps(note.aliases, ensure_ascii=False),
            json.dumps(note.sources, ensure_ascii=False),
            json.dumps(note.frontmatter, ensure_ascii=False),
            note.migration_batch,
            note.body,
            note.size,
            note.mtime_ns,
            note.sha256,
            created if isinstance(created, str) else None,
            updated if isinstance(updated, str) else None,
        ),
    )
    document_id = int(cursor.lastrowid)
    _insert_sections_tags_links(connection, document_id, note)
    return document_id


def _insert_sections_tags_links(
    connection: sqlite3.Connection, document_id: int, note: ParsedNote
) -> None:
    tags_search = search_text(" ".join(note.tags))
    title_search = search_text(note.title)
    for index, section in enumerate(note.sections):
        display = section.text
        connection.execute(
            """
            INSERT INTO sections (
                document_id, heading_path, anchor, line_start, line_end,
                title_search, heading_search, tags_search, text_search, text_norm, text_display
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document_id,
                section.heading_path,
                section.anchor,
                section.line_start,
                section.line_end,
                title_search if index == 0 else "",
                search_text(section.heading_path),
                tags_search if index == 0 else "",
                search_text(display),
                folded_text(display),
                display,
            ),
        )
    if not note.sections:
        connection.execute(
            """
            INSERT INTO sections (
                document_id, heading_path, anchor, line_start, line_end,
                title_search, heading_search, tags_search, text_search, text_norm, text_display
            ) VALUES (?, '', '', 1, 1, ?, '', ?, '', '', '')
            """,
            (document_id, title_search, tags_search),
        )
    for tag in note.tags:
        connection.execute("INSERT INTO tags(document_id, tag) VALUES (?, ?)", (document_id, tag))
    for link in note.resolved_links:
        connection.execute(
            """
            INSERT INTO links (
                document_id, target, heading, alias, kind, status, resolved_path, candidates_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document_id,
                link.target,
                link.heading,
                link.alias,
                link.kind,
                link.status,
                link.resolved_path,
                json.dumps(link.candidates, ensure_ascii=False),
            ),
        )


def _replace_links(connection: sqlite3.Connection, document_id: int, note: ParsedNote) -> None:
    connection.execute("DELETE FROM links WHERE document_id = ?", (document_id,))
    for link in note.resolved_links:
        connection.execute(
            """
            INSERT INTO links (
                document_id, target, heading, alias, kind, status, resolved_path, candidates_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document_id,
                link.target,
                link.heading,
                link.alias,
                link.kind,
                link.status,
                link.resolved_path,
                json.dumps(link.candidates, ensure_ascii=False),
            ),
        )


def _under_failed_prefix(path: str, failed_prefixes: set[str]) -> bool:
    for prefix in failed_prefixes:
        if not prefix:
            return True
        if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
            return True
    return False


def _read_note(
    item,
    settings: Settings,
    root: Path,
) -> tuple[ParsedNote | None, tuple[str, str, str | None] | None]:
    try:
        raw, info = open_vault_bytes(root, item.path, max_bytes=settings.max_file_bytes)
    except VaultOpenError as exc:
        reason = "too_large" if "too large" in str(exc) else "read_error"
        return None, (item.rel, reason, None)
    except OSError:
        return None, (item.rel, "read_error", None)
    if b"\x00" in raw:
        return None, (item.rel, "binary_contaminated", None)
    try:
        text = normalize_text(raw)
    except UnicodeDecodeError:
        return None, (item.rel, "decode_error", None)
    reason = quality_reason(raw, text, settings.max_file_bytes)
    if reason:
        return None, (item.rel, reason, None)
    rules = matching_rules(text)
    if rules:
        return None, (item.rel, "sensitive_match", rules[0])
    try:
        note = parse_note(
            item.rel,
            text,
            size=info.st_size,
            mtime_ns=getattr(info, "st_mtime_ns", item.mtime_ns),
            chunk_chars=settings.section_chunk_chars,
        )
    except FrontmatterError:
        return None, (item.rel, "frontmatter_error", None)
    if note.opt_out:
        return None, (item.rel, "opt_out", None)
    return note, None


def compute_scan_fingerprint(files: list) -> str:
    """Hash the scanned file list. Size and mtime only; no note content."""
    rows = sorted((item.rel, int(item.size), int(item.mtime_ns)) for item in files)
    payload = "\n".join(f"{rel}\t{size}\t{mtime}" for rel, size, mtime in rows)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_pipeline_digest(settings: Settings) -> str:
    """Hash config plus the modules that decide what gets indexed.

    A change to sensitive rules, parsing, the vault walker, or this module
    forces the next automatic run to do a full content-hash pass.
    """
    hasher = hashlib.sha256()
    hasher.update(settings.config_digest.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(SCHEMA_VERSION.encode("utf-8"))
    package = Path(__file__).resolve().parent
    for name in ("sensitive.py", "parser.py", "vault.py", "index_store.py"):
        hasher.update(b"\0")
        hasher.update((package / name).read_bytes())
    return hasher.hexdigest()


def _checkpoint(connection: sqlite3.Connection) -> None:
    """Best-effort WAL truncate. A busy reader must not fail a committed index."""
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.DatabaseError:
        return


def index_vault(
    vault: Path,
    database: Path,
    *,
    rebuild: bool = False,
    settings: Settings | None = None,
    config_path: Path | None = None,
    indexed_at: datetime | None = None,
) -> dict:
    """Index eligible notes. Writes only the SQLite database (and its parent directory)."""
    capabilities = assert_fts_capabilities()
    active = settings or load_settings(vault=vault, index_path=database, config_path=config_path)
    root = vault_root(vault)
    context = OutputContext.from_vault(root)
    database_path = canonical_database_path(database)
    if database_path.is_relative_to(root):
        raise ValueError("refusing to write the index inside the vault")
    # Whole database family before the scan; connect_writable repeats it.
    preflight_outputs(context, database_connect_set(database, writable=True))

    files, scan_failures = scan_markdown(root, active)
    failed_prefixes = {failure.path for failure in scan_failures}
    notes: list[ParsedNote] = []
    skipped: list[tuple[str, str, str | None]] = []
    for item in files:
        note, skip = _read_note(item, active, root)
        if skip:
            skipped.append(skip)
        elif note is not None:
            notes.append(note)
    resolve_links(notes)
    incoming = {note.rel: note for note in notes}
    scan_complete = not scan_failures

    connection = connect_writable(database, context)
    try:
        init_schema(connection)
        now = (indexed_at or datetime.now(UTC)).isoformat()
        renamed = 0
        removed = 0
        updated = 0
        unchanged = 0
        preserved = 0
        with connection:
            if rebuild:
                if not scan_complete:
                    raise ValueError(
                        "refusing --rebuild while the vault scan is incomplete; "
                        "fix directory access and retry"
                    )
                connection.execute("DELETE FROM sections")
                connection.execute("DELETE FROM documents")
                connection.execute("DELETE FROM skipped")
                connection.execute("DELETE FROM renames")
            existing = {
                row["path"]: row
                for row in connection.execute(
                    "SELECT id, path, size, mtime_ns, content_sha256, domain, subdomain "
                    "FROM documents"
                )
            }
            stored_pipeline_row = connection.execute(
                "SELECT value FROM meta WHERE key = 'pipeline_digest'"
            ).fetchone()
            stored_pipeline = None if stored_pipeline_row is None else stored_pipeline_row[0]
            live_pipeline = compute_pipeline_digest(active)
            # Identical note bytes still need new section rows when parsing changes.
            reprocess_pipeline = stored_pipeline != live_pipeline
            removed_paths = [path for path in existing if path not in incoming]
            added_paths = [path for path in incoming if path not in existing]
            removed_by_hash: dict[str, list[str]] = {}
            for path in removed_paths:
                if _under_failed_prefix(path, failed_prefixes):
                    continue
                removed_by_hash.setdefault(existing[path]["content_sha256"], []).append(path)
            added_by_hash: dict[str, list[str]] = {}
            for path in added_paths:
                added_by_hash.setdefault(incoming[path].sha256, []).append(path)

            renamed_new: set[str] = set()
            renamed_old: set[str] = set()
            if not rebuild:
                for digest, old_paths in removed_by_hash.items():
                    new_paths = added_by_hash.get(digest, [])
                    if len(old_paths) == 1 and len(new_paths) == 1:
                        old_path = old_paths[0]
                        new_path = new_paths[0]
                        note = incoming[new_path]
                        document_id = existing[old_path]["id"]
                        # Re-insert so folder-derived metadata and FTS rows match
                        # the new path. Inbound link targets are refreshed below.
                        _delete_document(connection, document_id)
                        new_id = _insert_document(connection, note)
                        connection.execute(
                            """
                            INSERT INTO renames(old_path, new_path, content_sha256, renamed_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (old_path, new_path, digest, now),
                        )
                        connection.execute(
                            "UPDATE links SET resolved_path = ? WHERE resolved_path = ?",
                            (new_path, old_path),
                        )
                        # Keep path maps coherent for later unchanged/link refresh.
                        existing.pop(old_path)
                        existing[new_path] = {
                            "id": new_id,
                            "path": new_path,
                            "size": note.size,
                            "mtime_ns": note.mtime_ns,
                            "content_sha256": note.sha256,
                            "domain": note.domain,
                            "subdomain": note.subdomain,
                        }
                        renamed_old.add(old_path)
                        renamed_new.add(new_path)
                        renamed += 1

            for path in removed_paths:
                if path in renamed_old:
                    continue
                if _under_failed_prefix(path, failed_prefixes):
                    preserved += 1
                    continue
                _delete_document(connection, existing[path]["id"])
                removed += 1

            for path, note in incoming.items():
                if path in renamed_new:
                    continue
                current = None if rebuild else existing.get(path)
                # Content hash is authoritative for note text. A pipeline change still
                # rebuilds section rows when those bytes are unchanged.
                if current and current["content_sha256"] == note.sha256 and not reprocess_pipeline:
                    if (
                        current["size"] != note.size
                        or current["mtime_ns"] != note.mtime_ns
                        or current["domain"] != note.domain
                        or current["subdomain"] != note.subdomain
                    ):
                        connection.execute(
                            """
                            UPDATE documents
                            SET size = ?, mtime_ns = ?, domain = ?, subdomain = ?,
                                path = ?, path_key = ?
                            WHERE id = ?
                            """,
                            (
                                note.size,
                                note.mtime_ns,
                                note.domain,
                                note.subdomain,
                                note.rel,
                                path_key(note.rel),
                                current["id"],
                            ),
                        )
                    unchanged += 1
                    continue
                if current:
                    _delete_document(connection, current["id"])
                _insert_document(connection, note)
                updated += 1

            # Refresh every note's outbound links against the current path set so
            # renames and new notes repair backlink/status metadata.
            path_to_id = {
                row["path"]: row["id"]
                for row in connection.execute("SELECT id, path FROM documents")
            }
            for note in notes:
                document_id = path_to_id.get(note.rel)
                if document_id is not None:
                    _replace_links(connection, document_id, note)

            connection.execute("DELETE FROM skipped")
            connection.executemany(
                "INSERT INTO skipped(path, reason, rule) VALUES (?, ?, ?)",
                skipped,
            )
            if rebuild:
                rebuild_fts(connection)
            verify_integrity(connection)
            _set_meta(connection, "schema_version", SCHEMA_VERSION)
            _set_meta(connection, "index_updated_at", now)
            _set_meta(connection, "config_digest", active.config_digest)
            _set_meta(connection, "sqlite_version", capabilities["sqlite_version"])
            _set_meta(connection, "scan_complete", "1" if scan_complete else "0")
            _set_meta(
                connection,
                "scan_failures",
                json.dumps(
                    [{"path": item.path, "error": item.error} for item in scan_failures],
                    ensure_ascii=False,
                ),
            )
            read_errors = sum(1 for _rel, reason, _rule in skipped if reason == "read_error")
            verification_complete = scan_complete and read_errors == 0
            _set_meta(connection, "scan_fingerprint", compute_scan_fingerprint(files))
            if verification_complete:
                _set_meta(connection, "pipeline_digest", live_pipeline)
                _set_meta(connection, "last_full_hash_verification_at", now)
        _checkpoint(connection)
        return {
            "documents": connection.execute("SELECT count(*) FROM documents").fetchone()[0],
            "skipped": len(skipped),
            "eligible": len(incoming) + len(skipped),
            "renamed": renamed,
            "removed": removed,
            "updated": updated,
            "unchanged": unchanged,
            "preserved_unscanned": preserved,
            "scan_complete": scan_complete,
            "scan_failures": [
                {"path": item.path, "error": item.error} for item in scan_failures
            ],
            "skip_reasons": _reason_counts(skipped),
            "read_errors": sum(1 for _rel, reason, _rule in skipped if reason == "read_error"),
            "verification_complete": scan_complete
            and not any(reason == "read_error" for _rel, reason, _rule in skipped),
            "scan_fingerprint": compute_scan_fingerprint(files),
            "pipeline_digest": live_pipeline if verification_complete else stored_pipeline,
            "reprocess_pipeline": reprocess_pipeline,
        }
    finally:
        connection.close()


def _reason_counts(skipped: list[tuple[str, str, str | None]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for _path, reason, rule in skipped:
        key = rule or reason
        counts[key] = counts.get(key, 0) + 1
    return counts
