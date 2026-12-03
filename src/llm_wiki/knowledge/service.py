"""Read-only retrieval API used by the MCP server and the dev search CLI."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Sequence

from llm_wiki.knowledge import __version__
from llm_wiki.knowledge import identity
from llm_wiki.knowledge.config import Settings
from llm_wiki.knowledge.freshness import meta_map, retrieval_gate, verify_document
from llm_wiki.knowledge.index_store import assert_fts_capabilities
from llm_wiki.knowledge.parser import content_sha256, folded_text, normalize_text, obsidian_anchor
from llm_wiki.knowledge.response_limits import fit_payload
from llm_wiki.knowledge.search import (
    QueryError,
    clamp,
    has_cjk,
    like_contains,
    like_prefix,
    match_expression,
    normalize_query,
)
from llm_wiki.knowledge.replica_boundary import replica_context, replica_mode_enabled
from llm_wiki.knowledge.synthetic_boundary import synthetic_mode_enabled, synthetic_staleness
from llm_wiki.knowledge.vault import (
    VaultOpenError,
    VaultPathError,
    open_vault_bytes,
    path_key,
    scan_markdown,
    validate_rel_path,
    vault_root,
)

_TOPIC_KINDS = frozenset({"auto", "tag", "domain", "type"})
_UNVERIFIED_REASONS = frozenset({"unreadable", "vault_unconfigured", "vault_unavailable"})


class QueryTimeout(TimeoutError):
    pass


class RetrievalBlocked(RuntimeError):
    """The index exists but fail-closed policy refuses note content."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def evidence_note(status: str | None, authoritative: Sequence[str]) -> str | None:
    if status in authoritative:
        return None
    label = status or "unknown"
    return f"Status '{label}': unreviewed or incomplete; verify before relying on it."


def _loads(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _safe_path(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return validate_rel_path(value)
    except VaultPathError:
        return None


class KnowledgeService:
    def __init__(self, settings: Settings, connection: sqlite3.Connection):
        self.settings = settings
        self.connection = connection
        self._meta_cache: dict[str, str] | None = None

    def _meta(self) -> dict[str, str]:
        if self._meta_cache is None:
            self._meta_cache = meta_map(self.connection)
        return self._meta_cache

    def _query(self, sql: str, params: Sequence[object] = ()):
        started = time.monotonic()
        limit_ms = self.settings.query_timeout_ms

        def handler() -> int:
            if (time.monotonic() - started) * 1000 > limit_ms:
                return 1
            return 0

        self.connection.set_progress_handler(handler, 1000)
        try:
            return self.connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "interrupt" in str(exc).lower():
                raise QueryTimeout("query exceeded the time limit") from exc
            raise
        finally:
            self.connection.set_progress_handler(None, 0)

    def _document_sha(self, path: str) -> str | None:
        row = self.connection.execute(
            "SELECT content_sha256 FROM documents WHERE path_key = ?",
            (path_key(path),),
        ).fetchone()
        return None if row is None else row["content_sha256"]

    def _live_ok(self, path: str, expected_sha: str | None = None) -> bool:
        digest = expected_sha if expected_sha is not None else self._document_sha(path)
        if digest is None:
            return False
        return verify_document(self.settings, path=path, expected_sha256=digest).ok

    def _unique(self, rows, row_limit: int, excerpt_of, score_of) -> list[dict]:
        results = []
        seen: set[str] = set()
        suppressed = 0
        for row in rows:
            if row["path"] in seen:
                continue
            seen.add(row["path"])
            if not self._live_ok(row["path"], row["content_sha256"]):
                suppressed += 1
                continue
            item = self._row_result(row, excerpt_of(row), score_of(row))
            if item:
                results.append(item)
            if len(results) >= row_limit:
                break
        self._last_suppressed = suppressed
        return results

    def _fit(self, payload: dict) -> dict:
        return fit_payload(payload, self.settings.max_response_bytes)

    def _blocked_payload(self, reason: str) -> dict:
        meta = self._meta()
        return self._fit(
            {
                "error": "retrieval_blocked",
                "blocked_reason": reason,
                "results": [],
                "total_matches": 0,
                "truncated": False,
                "index_updated_at": meta.get("index_updated_at"),
                "config_digest": self.settings.config_digest,
                "stored_config_digest": meta.get("config_digest"),
                "hint": (
                    f"Run {identity.INDEX_COMMAND} after vault or config changes. "
                    "get_knowledge_status remains available for diagnosis."
                ),
            }
        )

    def _live_scan_failures(self) -> list[dict]:
        """Failures from a scan performed now, not the stored index-build result."""
        if synthetic_mode_enabled():
            return []
        if self.settings.vault is None:
            return [{"path": "", "error": "vault_unconfigured"}]
        try:
            _files, failures = scan_markdown(self.settings.vault, self.settings)
        except OSError as exc:
            return [{"path": "", "error": f"{type(exc).__name__}: {exc}"}]
        return [{"path": item.path, "error": item.error} for item in failures]

    def _retrieval_block(self) -> dict | None:
        gate = retrieval_gate(self.settings, self._meta())
        if not gate.ok:
            return self._blocked_payload(gate.reason or "retrieval_blocked")
        if self._live_scan_failures():
            return self._blocked_payload("live_scan_incomplete")
        return None

    def _filters(
        self,
        *,
        domain: str | None,
        note_type: str | None,
        status: str | None,
        tags: Sequence[str] | None,
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if domain:
            if len(domain) > 256 or "\x00" in domain:
                raise QueryError("domain filter is invalid")
            clauses.append("(d.domain = ? OR d.domain LIKE ? ESCAPE '\\')")
            params.extend([domain, like_prefix(domain)])
        if note_type:
            clauses.append("d.type = ?")
            params.append(note_type)
        if status:
            clauses.append("d.status = ?")
            params.append(status)
        for tag in tags or ():
            if not isinstance(tag, str) or not tag or len(tag) > 128:
                raise QueryError("tag filter is invalid")
            clauses.append("EXISTS (SELECT 1 FROM tags t WHERE t.document_id = d.id AND t.tag = ?)")
            params.append(tag)
        if replica_mode_enabled():
            allowed = sorted(replica_context().allowed_paths)
            placeholders = ",".join("?" * len(allowed))
            clauses.append(f"d.path IN ({placeholders})")
            params.extend(allowed)
        where = (" AND " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def _row_result(self, row: sqlite3.Row, excerpt: str, score: float) -> dict | None:
        rel = _safe_path(row["path"])
        if rel is None:
            return None
        status = row["status"]
        text = (excerpt or "").replace("\n", " ").strip()
        if len(text) > self.settings.excerpt_chars:
            text = text[: self.settings.excerpt_chars - 1] + "…"
        return {
            "path": rel,
            "note_id": row["note_id"],
            "title": row["title"],
            "heading_path": row["heading_path"],
            "anchor": row["anchor"],
            "line_start": row["line_start"],
            "line_end": row["line_end"],
            "excerpt": text,
            "score": round(score, 4),
            "type": row["type"],
            "status": status,
            "domain": row["domain"],
            "tags": _loads(row["tags_json"], []),
            "sources": _loads(row["sources_json"], []),
            "updated": row["updated"],
            "migration_batch": row["migration_batch"],
            "evidence_note": evidence_note(status, self.settings.authoritative_statuses),
        }

    def search_knowledge(
        self,
        query: str,
        *,
        limit: int | None = None,
        domain: str | None = None,
        note_type: str | None = None,
        status: str | None = None,
        tags: Sequence[str] | None = None,
        match: str = "all",
    ) -> dict:
        blocked = self._retrieval_block()
        if blocked is not None:
            return blocked
        text = normalize_query(query, self.settings)
        row_limit = clamp(
            self.settings.default_search_limit if limit is None else limit,
            self.settings.default_search_limit,
            self.settings.max_search_limit,
        )
        where, filter_params = self._filters(
            domain=domain, note_type=note_type, status=status, tags=tags
        )
        self._last_suppressed = 0
        if has_cjk(text) and len(folded_text(text)) < 3:
            payload = self._search_like(text, row_limit, where, filter_params)
        elif has_cjk(text):
            payload = self._search_trigram(text, row_limit, where, filter_params)
        else:
            expression = match_expression(text, match, self.settings)
            columns = """
                d.path, d.note_id, d.title, d.type, d.status, d.domain, d.tags_json,
                d.sources_json, d.updated, d.migration_batch, d.content_sha256,
                s.heading_path, s.anchor, s.line_start, s.line_end,
                snippet(sections_fts, -1, '', '', ' … ', 32) AS excerpt,
                bm25(sections_fts, 8.0, 4.0, 3.0, 1.0) AS raw_score
            """
            base = f"""
                FROM sections_fts
                JOIN sections s ON s.id = sections_fts.rowid
                JOIN documents d ON d.id = s.document_id
                WHERE sections_fts MATCH ? {where}
            """
            total = self._query(
                f"SELECT count(DISTINCT d.id) {base}", (expression, *filter_params)
            )[0][0]
            rows = self._query(
                f"SELECT {columns} {base} ORDER BY raw_score LIMIT ?",
                (expression, *filter_params, _fetch_cap(row_limit)),
            )
            results = self._unique(
                rows,
                row_limit,
                lambda row: row["excerpt"],
                lambda row: -float(row["raw_score"]),
            )
            meta = self._meta()
            payload = {
                "results": results,
                "total_matches": total,
                "truncated": total > len(results),
                "suppressed_stale": self._last_suppressed,
                "index_updated_at": meta.get("index_updated_at"),
            }
        payload["suppressed_stale"] = getattr(self, "_last_suppressed", 0)
        return self._fit(payload)

    def _search_trigram(self, text: str, row_limit: int, where: str, filter_params: list) -> dict:
        expression = '"' + folded_text(text).replace('"', '""') + '"'
        columns = """
            d.path, d.note_id, d.title, d.type, d.status, d.domain, d.tags_json,
            d.sources_json, d.updated, d.migration_batch, d.content_sha256,
            s.heading_path, s.anchor, s.line_start, s.line_end, s.text_display,
            bm25(sections_tri) AS raw_score
        """
        base = f"""
            FROM sections_tri
            JOIN sections s ON s.id = sections_tri.rowid
            JOIN documents d ON d.id = s.document_id
            WHERE sections_tri MATCH ? {where}
        """
        total = self._query(
            f"SELECT count(DISTINCT d.id) {base}", (expression, *filter_params)
        )[0][0]
        rows = self._query(
            f"SELECT {columns} {base} ORDER BY raw_score LIMIT ?",
            (expression, *filter_params, _fetch_cap(row_limit)),
        )
        results = self._unique(
            rows,
            row_limit,
            lambda row: _window(row["text_display"], text, self.settings.excerpt_chars),
            lambda row: -float(row["raw_score"]),
        )
        meta = self._meta()
        return {
            "results": results,
            "total_matches": total,
            "truncated": total > len(results),
            "index_updated_at": meta.get("index_updated_at"),
        }

    def _search_like(self, text: str, row_limit: int, where: str, filter_params: list) -> dict:
        cap = min(row_limit, self.settings.short_cjk_row_cap)
        pattern = like_contains(folded_text(text))
        base = f"""
            FROM sections s
            JOIN documents d ON d.id = s.document_id
            WHERE s.text_norm LIKE ? ESCAPE '\\' {where}
        """
        total = self._query(
            f"SELECT count(DISTINCT d.id) {base}", (pattern, *filter_params)
        )[0][0]
        rows = self._query(
            f"""
            SELECT d.path, d.note_id, d.title, d.type, d.status, d.domain, d.tags_json,
                   d.sources_json, d.updated, d.migration_batch, d.content_sha256,
                   s.heading_path, s.anchor, s.line_start, s.line_end, s.text_display
            {base}
            LIMIT ?
            """,
            (pattern, *filter_params, cap),
        )
        results = self._unique(
            rows,
            row_limit,
            lambda row: _window(row["text_display"], text, self.settings.excerpt_chars),
            lambda _row: 0.0,
        )
        meta = self._meta()
        return {
            "results": results,
            "total_matches": total,
            "truncated": total > len(results),
            "index_updated_at": meta.get("index_updated_at"),
        }

    def get_note(
        self,
        *,
        path: str | None = None,
        note_id: str | None = None,
        section: str | None = None,
        offset: int = 0,
        max_chars: int | None = None,
    ) -> dict:
        blocked = self._retrieval_block()
        if blocked is not None:
            blocked["found"] = False
            return blocked
        if (path is None) == (note_id is None):
            raise QueryError("provide exactly one of path or note_id")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise QueryError("offset must be a non-negative integer")
        char_limit = clamp(
            self.settings.default_note_chars if max_chars is None else max_chars,
            self.settings.default_note_chars,
            self.settings.max_note_chars,
        )
        if path is not None:
            rel = validate_rel_path(path)
            rows = self._query("SELECT * FROM documents WHERE path_key = ?", (path_key(rel),))
            if not rows:
                return {"found": False, "path": rel}
            document = rows[0]
        else:
            if not isinstance(note_id, str) or not note_id or len(note_id) > 512 or "\x00" in note_id:
                raise QueryError("note_id is invalid")
            rows = self._query("SELECT * FROM documents WHERE note_id = ? ORDER BY path", (note_id,))
            if not rows:
                return {"found": False, "note_id": note_id}
            if len(rows) > 1:
                chosen = self._duplicate_note(note_id, rows)
                if chosen is None or "error" in chosen or chosen.get("ambiguous"):
                    return chosen if isinstance(chosen, dict) else {"found": False, "note_id": note_id}
                document = chosen["document"]
            else:
                document = rows[0]
        rel = _safe_path(document["path"])
        if rel is None:
            return {"found": False}
        if replica_mode_enabled() and rel not in replica_context().allowed_paths:
            if path is not None:
                return {"found": False, "path": rel}
            return {"found": False, "note_id": note_id}
        decision = verify_document(
            self.settings,
            path=rel,
            expected_sha256=document["content_sha256"],
        )
        if not decision.ok:
            # ID lookup must not reveal the indexed path or any other stored
            # metadata once live eligibility fails. A path lookup may echo only
            # the path the caller already supplied.
            withheld = {
                "found": False,
                "blocked_reason": decision.reason,
                "error": "stale_or_excluded",
                "hint": f"Re-run {identity.INDEX_COMMAND}. Stale, deleted, excluded, sensitive, and opted-out notes are not served.",
            }
            if path is not None:
                withheld["path"] = validate_rel_path(path)
            return withheld
        sections = self._query(
            """
            SELECT heading_path, anchor, line_start, line_end, text_display
            FROM sections WHERE document_id = ? ORDER BY id
            """,
            (document["id"],),
        )
        links = self._query(
            """
            SELECT target, kind, status, resolved_path, candidates_json
            FROM links WHERE document_id = ? ORDER BY id
            """,
            (document["id"],),
        )
        content = document["body"] or ""
        if section:
            needle = section.casefold()
            anchor_needle = obsidian_anchor(section)
            matched = [
                row
                for row in sections
                if (row["heading_path"] or "").casefold() == needle
                or (row["anchor"] or "") == needle
                or (row["anchor"] or "") == anchor_needle
            ]
            if not matched:
                return self._fit(
                    {
                        "found": True,
                        "path": rel,
                        "note_id": document["note_id"],
                        "error": "section_not_found",
                        "section": section,
                        "message": "No section matches that heading or anchor.",
                        "sections": [
                            {"heading_path": row["heading_path"], "anchor": row["anchor"]}
                            for row in sections
                        ],
                    }
                )
            content = "\n\n".join(row["text_display"] for row in matched if row["text_display"])
        # The public cursor is a character offset into `content`. It is rewritten
        # after response fitting so it matches the text actually returned.
        chunk = content[offset : offset + char_limit]
        truncated = offset + len(chunk) < len(content)
        next_offset = offset + len(chunk) if truncated else None
        outlinks = []
        attachments = []
        for link in links:
            resolved, resolved_withheld = self._visible_link_path(link["resolved_path"])
            item = {
                "target": link["target"],
                "resolved_path": resolved,
                "kind": link["kind"],
                "status": link["status"],
            }
            if resolved_withheld:
                item["resolved_withheld"] = True
            if link["status"] == "ambiguous":
                candidates, withheld = self._visible_candidates(link["candidates_json"])
                item["candidates"] = candidates
                if withheld:
                    item["candidates_withheld"] = True
            if link["kind"] == "wikilink":
                outlinks.append(item)
            else:
                attachments.append(link["target"])
        status = document["status"]
        payload = {
            "found": True,
            "path": rel,
            "note_id": document["note_id"],
            "title": document["title"],
            "type": document["type"],
            "status": status,
            "sources": _loads(document["sources_json"], []),
            "migration_batch": document["migration_batch"],
            "updated": document["updated"],
            "frontmatter": _loads(document["frontmatter_json"], {}),
            "content": chunk,
            "sections": [
                {
                    "heading_path": row["heading_path"],
                    "anchor": row["anchor"],
                    "line_start": row["line_start"],
                    "line_end": row["line_end"],
                }
                for row in sections
            ],
            "outlinks": outlinks,
            "attachments": attachments,
            "content_sha256": document["content_sha256"],
            "evidence_note": evidence_note(status, self.settings.authoritative_statuses),
            "truncated": truncated,
            "next_offset": next_offset,
        }
        return self._align_note_page(self._fit(payload), content, offset, rel)

    def _duplicate_note(self, note_id: str, rows) -> dict:
        """Choose among rows that share a note id without disclosing stale paths."""
        eligible = []
        unverified = 0
        for row in rows:
            rel = _safe_path(row["path"])
            if rel is None:
                continue
            decision = verify_document(
                self.settings,
                path=rel,
                expected_sha256=row["content_sha256"],
            )
            if decision.ok:
                eligible.append(row)
            elif decision.reason in _UNVERIFIED_REASONS:
                unverified += 1
        if unverified:
            return {
                "found": False,
                "error": "eligibility_unverified",
                "note_id": note_id,
                "unverified_count": unverified,
                "message": (
                    "Candidate paths are withheld because one or more notes "
                    "with this id could not be re-validated."
                ),
            }
        if len(eligible) > 1:
            candidates = [rel for row in eligible if (rel := _safe_path(row["path"]))]
            return {
                "found": False,
                "ambiguous": True,
                "note_id": note_id,
                "candidates": candidates,
            }
        if len(eligible) == 1:
            return {"document": eligible[0]}
        return {
            "found": False,
            "note_id": note_id,
            "error": "stale_or_excluded",
            "hint": (
                f"Re-run {identity.INDEX_COMMAND}. Stale, deleted, excluded, sensitive, "
                "and opted-out notes are not served."
            ),
        }

    def _visible_link_path(self, path: str | None) -> tuple[str | None, bool]:
        """Return a resolved path only when that note is eligible right now."""
        if not path:
            return None, False
        rel = _safe_path(path)
        if rel is None:
            return None, False
        digest = self._document_sha(rel)
        if digest is None:
            return None, True
        decision = verify_document(self.settings, path=rel, expected_sha256=digest)
        if decision.ok:
            return rel, False
        return None, True

    def _visible_candidates(self, raw: str | None) -> tuple[list[str], bool]:
        visible: list[str] = []
        withheld = False
        for candidate in _loads(raw, []):
            if not isinstance(candidate, str):
                withheld = True
                continue
            rel, was_withheld = self._visible_link_path(candidate)
            if rel is not None:
                visible.append(rel)
            elif was_withheld:
                withheld = True
        return visible, withheld

    def _align_note_page(self, fitted: dict, content: str, offset: int, rel: str) -> dict:
        """Set next_offset from the content string that survived fitting."""
        if fitted.get("error") == "response_too_large":
            return {
                "error": "response_too_large",
                "message": fitted.get("message")
                or (
                    f"response exceeded {self.settings.max_response_bytes} UTF-8 bytes "
                    "and cannot include a continuable note page"
                ),
                "found": True,
                "path": rel,
            }
        returned = fitted.get("content")
        if not isinstance(returned, str):
            fitted.pop("next_offset", None)
            return fitted
        if not content.startswith(returned, offset):
            return {
                "error": "response_too_large",
                "message": (
                    f"response exceeded {self.settings.max_response_bytes} UTF-8 bytes "
                    "and cannot include a continuable note page"
                ),
                "found": True,
                "path": rel,
            }
        end = offset + len(returned)
        if end == offset and offset < len(content):
            return {
                "error": "response_too_large",
                "message": (
                    f"response exceeded {self.settings.max_response_bytes} UTF-8 bytes "
                    "and cannot include note content"
                ),
                "found": True,
                "path": rel,
            }
        if end < len(content):
            fitted["truncated"] = True
            fitted["next_offset"] = end
        else:
            fitted["next_offset"] = None
        return fitted

    def search_by_topic(
        self,
        topic: str | None = None,
        *,
        kind: str = "auto",
        limit: int | None = None,
        offset: int = 0,
    ) -> dict:
        blocked = self._retrieval_block()
        if blocked is not None:
            return blocked
        if kind not in _TOPIC_KINDS:
            raise QueryError("kind must be tag, domain, type, or auto")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise QueryError("offset must be a non-negative integer")
        row_limit = clamp(
            self.settings.default_topic_limit if limit is None else limit,
            self.settings.default_topic_limit,
            self.settings.max_topic_limit,
        )
        eligible, unverified = self._eligible_documents()
        if unverified:
            return self._fit(
                {
                    "error": "eligibility_unverified",
                    "message": (
                        "Topic metadata is withheld because some indexed notes "
                        "could not be re-validated."
                    ),
                    "unverified_count": unverified,
                    "topics": {},
                    "results": [],
                    "total_matches": 0,
                    "truncated": False,
                }
            )
        if topic is None or topic == "":
            return self._list_topics(kind, row_limit, offset, eligible)
        if len(topic) > 256 or "\x00" in topic:
            raise QueryError("topic is invalid")
        resolved = kind if kind != "auto" else _auto_kind(eligible, topic)
        matched = [row for row in eligible if _topic_matches(resolved, topic, row)]
        # Ineligible-only topics are indistinguishable from unknown topics.
        total = len(matched)
        page = matched[offset : offset + row_limit]
        results = [self._topic_result(row) for row in page]
        return self._fit(
            {
                "kind": resolved,
                "topic": topic,
                "results": results,
                "total_matches": total,
                "truncated": offset + len(results) < total,
                "suppressed_stale": 0,
            }
        )

    def _eligible_documents(self) -> tuple[list[sqlite3.Row], int]:
        """Indexed notes that still pass the live eligibility checks."""
        rows = self._query(
            """
            SELECT path, note_id, title, type, status, tags_json, sources_json, updated, domain,
                   content_sha256
            FROM documents
            ORDER BY path
            """
        )
        eligible: list[sqlite3.Row] = []
        unverified = 0
        for row in rows:
            rel = _safe_path(row["path"])
            if rel is None:
                continue
            if replica_mode_enabled() and rel not in replica_context().allowed_paths:
                continue
            decision = verify_document(
                self.settings,
                path=rel,
                expected_sha256=row["content_sha256"],
            )
            if decision.ok:
                eligible.append(row)
            elif decision.reason in _UNVERIFIED_REASONS:
                unverified += 1
        return eligible, unverified

    def _topic_result(self, row: sqlite3.Row) -> dict:
        rel = _safe_path(row["path"]) or row["path"]
        return {
            "path": rel,
            "note_id": row["note_id"],
            "title": row["title"],
            "type": row["type"],
            "status": row["status"],
            "domain": row["domain"],
            "tags": _loads(row["tags_json"], []),
            "sources": _loads(row["sources_json"], []),
            "updated": row["updated"],
            "evidence_note": evidence_note(row["status"], self.settings.authoritative_statuses),
        }

    def _list_topics(
        self, kind: str, row_limit: int, offset: int, rows: Sequence[sqlite3.Row]
    ) -> dict:
        selected = ("tag", "domain", "type") if kind == "auto" else (kind,)
        counts: dict[str, dict[str, int]] = {name: {} for name in selected}
        for row in rows:
            if "tag" in counts:
                for tag in _loads(row["tags_json"], []):
                    if isinstance(tag, str) and tag:
                        counts["tag"][tag] = counts["tag"].get(tag, 0) + 1
            if "domain" in counts and row["domain"]:
                domain = row["domain"]
                counts["domain"][domain] = counts["domain"].get(domain, 0) + 1
            if "type" in counts:
                note_type = row["type"] or ""
                counts["type"][note_type] = counts["type"].get(note_type, 0) + 1
        groups: dict[str, list[dict]] = {}
        truncated = False
        for name, bucket in counts.items():
            ordered = sorted(bucket.items(), key=lambda item: (-item[1], item[0]))
            groups[name] = [
                {"topic": topic, "count": count}
                for topic, count in ordered[offset : offset + row_limit]
            ]
            truncated = truncated or len(ordered) > offset + row_limit
        return self._fit({"topics": groups, "truncated": truncated})

    def _replica_path_clause(self) -> tuple[str, list[object]]:
        if not replica_mode_enabled():
            return "", []
        allowed = sorted(replica_context().allowed_paths)
        placeholders = ",".join("?" * len(allowed))
        return f" WHERE path IN ({placeholders})", list(allowed)

    def get_knowledge_status(self) -> dict:
        capabilities = assert_fts_capabilities()
        meta = self._meta()
        path_clause, path_params = self._replica_path_clause()
        documents = self._query(f"SELECT count(*) FROM documents{path_clause}", path_params)[0][0]
        sections = self._query(
            f"""
            SELECT count(*) FROM sections
            WHERE document_id IN (SELECT id FROM documents{path_clause})
            """,
            path_params,
        )[0][0]
        if replica_mode_enabled():
            unresolved = self._query(
                f"""
                SELECT count(*) FROM links
                WHERE status = 'unresolved' AND kind = 'wikilink'
                AND document_id IN (SELECT id FROM documents{path_clause})
                """,
                path_params,
            )[0][0]
        else:
            unresolved = self._query(
                "SELECT count(*) FROM links WHERE status = 'unresolved' AND kind = 'wikilink'"
            )[0][0]
        domains = {
            row["domain"]: row["count"]
            for row in self._query(
                f"SELECT domain, count(*) AS count FROM documents{path_clause} "
                "GROUP BY domain ORDER BY count DESC",
                path_params,
            )
        }
        by_status = {
            row["status"] or "unknown": row["count"]
            for row in self._query(
                f"SELECT status, count(*) AS count FROM documents{path_clause} "
                "GROUP BY status ORDER BY count DESC",
                path_params,
            )
        }
        by_type = {
            row["type"] or "unknown": row["count"]
            for row in self._query(
                f"SELECT type, count(*) AS count FROM documents{path_clause} "
                "GROUP BY type ORDER BY count DESC",
                path_params,
            )
        }
        if replica_mode_enabled():
            skipped: list[dict] = []
            skipped_count = 0
        else:
            skipped_rows = self._query("SELECT path, reason, rule FROM skipped ORDER BY path")
            skipped = [
                {"path": row["path"], "reason": row["reason"], "rule": row["rule"]}
                for row in skipped_rows
                if _safe_path(row["path"])
            ]
            skipped_count = len(skipped)
        stale, eligible_count, stale_details, live_failures = self._staleness()
        if replica_mode_enabled():
            allowed = replica_context().allowed_paths
            stale_details = [item for item in stale_details if item.get("path") in allowed]
            stale = len(stale_details)
            if live_failures:
                live_failures = [
                    item
                    for item in live_failures
                    if item.get("path") in allowed
                ] or [{"path": "", "error": "replica_scan_incomplete"}]
            eligible_count = len(allowed)
        gate = retrieval_gate(self.settings, meta)
        scan_failures = _loads(meta.get("scan_failures"), [])
        if not isinstance(scan_failures, list):
            scan_failures = []
        live_complete = not live_failures
        if not gate.ok:
            retrieval_allowed = False
            retrieval_reason = gate.reason
        elif not live_complete:
            retrieval_allowed = False
            retrieval_reason = "live_scan_incomplete"
        else:
            retrieval_allowed = True
            retrieval_reason = None
        return self._fit(
            {
                "index_missing": False,
                "schema_version": meta.get("schema_version"),
                "index_updated_at": meta.get("index_updated_at"),
                "documents": documents,
                "sections": sections,
                "links_unresolved": unresolved,
                "domains": domains,
                "by_status": by_status,
                "by_type": by_type,
                "skipped": skipped,
                "skipped_count": skipped_count,
                "eligible_files": eligible_count,
                "accounted": documents + skipped_count,
                "replica_manifest_id": meta.get("replica_manifest_id") if replica_mode_enabled() else None,
                "replica_mode": replica_mode_enabled(),
                "stale_files": stale,
                "stale_details": stale_details[:50],
                "scan_complete": meta.get("scan_complete", "1") != "0",
                "scan_failures": scan_failures,
                "live_scan_complete": live_complete,
                "live_scan_failures": live_failures,
                "retrieval_allowed": retrieval_allowed,
                "retrieval_blocked_reason": retrieval_reason,
                "sqlite_version": capabilities["sqlite_version"],
                "tokenizers": capabilities["tokenizers"],
                "server_version": __version__,
                "config_digest": self.settings.config_digest,
                "stored_config_digest": meta.get("config_digest"),
            }
        )

    def _staleness(self) -> tuple[int | None, int | None, list[dict], list[dict]]:
        """Compare indexed hashes to live vault content.

        Size and mtime may match after a same-length rewrite; content hashes do not.
        Between this check and a later retrieval call the vault can still change.
        The fourth value is this call's scan failures, separate from index-build meta.
        """
        if synthetic_mode_enabled():
            return synthetic_staleness(self.connection)
        if self.settings.vault is None:
            return None, None, [], [{"path": "", "error": "vault_unconfigured"}]
        try:
            files, failures = scan_markdown(self.settings.vault, self.settings)
            root = vault_root(self.settings.vault)
        except (FileNotFoundError, NotADirectoryError, OSError) as exc:
            return None, None, [], [{"path": "", "error": f"{type(exc).__name__}: {exc}"}]
        live_failures = [{"path": item.path, "error": item.error} for item in failures]
        disk = {item.rel: item for item in files}
        documents = {
            row["path"]: row
            for row in self.connection.execute(
                "SELECT path, size, mtime_ns, content_sha256 FROM documents"
            )
        }
        skipped = {row["path"] for row in self.connection.execute("SELECT path FROM skipped")}
        details: list[dict] = []

        for rel, item in disk.items():
            if rel in documents:
                row = documents[rel]
                try:
                    raw, _info = open_vault_bytes(
                        root, item.path, max_bytes=self.settings.max_file_bytes
                    )
                    digest = content_sha256(normalize_text(raw))
                except (VaultOpenError, OSError, UnicodeDecodeError):
                    details.append({"path": rel, "reason": "unreadable"})
                    continue
                if digest != row["content_sha256"]:
                    details.append({"path": rel, "reason": "content_changed"})
            elif rel not in skipped:
                details.append({"path": rel, "reason": "not_indexed"})
            else:
                decision = verify_document(self.settings, path=rel, expected_sha256="")
                if decision.reason == "content_changed":
                    details.append({"path": rel, "reason": "now_indexable"})
                elif decision.reason not in {None, "content_changed"} and decision.ok is False:
                    # Still skipped for a (possibly different) policy reason — not stale.
                    pass

        failed_prefixes = {failure.path for failure in failures}
        for rel in documents:
            if rel in disk:
                continue
            if any(
                rel == prefix or rel.startswith(prefix.rstrip("/") + "/")
                for prefix in failed_prefixes
            ):
                details.append({"path": rel, "reason": "unscanned_preserved"})
            else:
                details.append({"path": rel, "reason": "deleted"})

        for rel in skipped:
            if rel not in disk:
                details.append({"path": rel, "reason": "skipped_missing"})

        seen: set[str] = set()
        unique: list[dict] = []
        for item in details:
            if item["path"] in seen:
                continue
            seen.add(item["path"])
            unique.append(item)
        return len(unique), len(disk), unique, live_failures


def _auto_kind(rows: Sequence[sqlite3.Row], topic: str) -> str:
    for row in rows:
        tags = _loads(row["tags_json"], [])
        if isinstance(tags, list) and topic in tags:
            return "tag"
    for row in rows:
        if row["type"] == topic:
            return "type"
    return "domain"


def _topic_matches(kind: str, topic: str, row: sqlite3.Row) -> bool:
    if kind == "tag":
        tags = _loads(row["tags_json"], [])
        return isinstance(tags, list) and topic in tags
    if kind == "type":
        return row["type"] == topic
    domain = row["domain"] or ""
    return domain == topic or domain.startswith(topic.rstrip("/") + "/")


def _fetch_cap(row_limit: int) -> int:
    return min(max(row_limit * 8, row_limit), 200)


def _window(text: str, needle: str, limit: int) -> str:
    if not text:
        return ""
    folded = folded_text(text)
    index = folded.find(folded_text(needle))
    if index < 0:
        return text[:limit]
    start = max(0, index - limit // 4)
    return text[start : start + limit]
