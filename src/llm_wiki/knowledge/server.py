"""Local stdio MCP server. Reads the SQLite index and never writes it."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from llm_wiki.knowledge import __version__
from llm_wiki.knowledge.config import DEFAULT_CONFIG, Settings, load_settings
from llm_wiki.knowledge import identity
from llm_wiki.knowledge.index_store import (
    IndexIntegrityError, assert_fts_capabilities, connect_readonly, probe_readonly_index,
)
from llm_wiki.knowledge.output_guard import OutputContext
from llm_wiki.knowledge.search import QueryError
from llm_wiki.knowledge.service import KnowledgeService, QueryTimeout, RetrievalBlocked
from llm_wiki.knowledge.replica_boundary import (
    ReplicaBoundaryError,
    open_verified_replica,
    replica_context,
    replica_mode_enabled,
)
from llm_wiki.knowledge.synthetic_boundary import (
    open_synthetic_index,
    synthetic_mode_enabled,
)
from llm_wiki.knowledge.vault import VaultPathError

log = logging.getLogger("llm_wiki.knowledge")

_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


@contextmanager
def open_service() -> Iterator[tuple[Settings, KnowledgeService | None]]:
    """Read-only service, or None without a vault, an index, or a safe index path.

    No SQLite file is opened unless ``settings.vault`` builds an ``OutputContext``
    and the database family passes the read-only preflight. Synthetic mode builds
    an in-memory index from the built-in corpus and does not read those paths.
    """
    if synthetic_mode_enabled():
        settings = load_settings(
            vault=None,
            index_path=None,
            config_path=DEFAULT_CONFIG,
            apply_env_paths=False,
        )
        connection = open_synthetic_index(settings)
        try:
            yield settings, KnowledgeService(settings, connection)
        finally:
            connection.close()
        return
    if replica_mode_enabled():
        ctx = replica_context()
        try:
            settings, connection, _verified = open_verified_replica(
                vault=ctx.vault,
                index_path=ctx.index_path,
                manifest_path=ctx.manifest_path,
                config_path=ctx.config_path,
            )
        except ReplicaBoundaryError as exc:
            log.warning("refusing to open replica index: %s", exc)
            yield ctx.settings, None
            return
        try:
            yield settings, KnowledgeService(settings, connection)
        finally:
            connection.close()
        return
    settings = load_settings()
    index_path = settings.index_path
    connection = None
    if settings.vault is not None and index_path is not None and index_path.is_file():
        try:
            context = OutputContext.from_vault(settings.vault)
            connection = connect_readonly(index_path, context)
            probe_readonly_index(connection)
        except (OSError, ValueError, sqlite3.Error, IndexIntegrityError):
            log.warning("refusing to open the index: missing, unsafe or unreadable index")
            if connection is not None:
                connection.close()
            connection = None
    if connection is None:
        yield settings, None
        return
    try:
        yield settings, KnowledgeService(settings, connection)
    finally:
        connection.close()


def _failure(exc: Exception) -> dict:
    if isinstance(exc, (QueryError, VaultPathError)):
        return {"error": "invalid_argument", "message": str(exc)}
    if isinstance(exc, RetrievalBlocked):
        return {
            "error": "retrieval_blocked",
            "blocked_reason": exc.reason,
            "hint": f"Run {identity.INDEX_COMMAND}. get_knowledge_status remains available.",
        }
    if isinstance(exc, QueryTimeout):
        return {"error": "query_timeout"}
    if isinstance(exc, FileNotFoundError):
        return {"error": "index_missing"}
    log.exception("knowledge query failed")
    return {"error": "query_failed"}


def missing_index_details() -> dict[str, str]:
    """Explain why the read-only server could not open an index."""
    settings = load_settings()
    if settings.vault is None or settings.index_path is None:
        return {
            "reason": "paths_unconfigured",
            "hint": (
                "Set LLM_WIKI_VAULT and LLM_WIKI_INDEX, or start the server with "
                "--vault and --index. The server does not create the database."
            ),
        }
    if not settings.index_path.is_file():
        return {
            "reason": "index_file_missing",
            "hint": (
                f"The configured index file is missing. Run {identity.INDEX_COMMAND} to build it. "
                "The server does not create it."
            ),
        }
    return {
        "reason": "index_unreadable",
        "hint": (
            "The configured index could not be opened read-only. "
            "Run llm-wiki doctor to inspect the resolved paths."
        ),
    }


def _missing() -> dict:
    payload = {"error": "index_missing"}
    payload.update(missing_index_details())
    return payload


def build_server() -> MCPServer:
    server = MCPServer(
        identity.MCP_SERVER_NAME,
        instructions=(
            "Read-only search over the local Markdown vault index. "
            "Every result includes status and evidence_note. "
            "Unreviewed, draft, and deferred notes are not authoritative evidence. "
            "Stale, deleted, excluded, sensitive, and opted-out notes are not served. "
            "This server cannot edit notes, write the index, or run commands. "
            "Local MCP transport does not keep retrieved text local if the client "
            "uses a cloud LLM."
        ),
        version=__version__,
    )

    @server.tool(annotations=_READ_ONLY)
    def search_knowledge(
        query: str,
        limit: int = 10,
        domain: str | None = None,
        type: str | None = None,
        status: str | None = None,
        tags: list[str] | None = None,
        match: str = "all",
    ) -> dict:
        """Keyword-search indexed notes. Results include status and an evidence note."""
        try:
            with open_service() as (_settings, service):
                if service is None:
                    return _missing()
                return service.search_knowledge(
                    query,
                    limit=limit,
                    domain=domain,
                    note_type=type,
                    status=status,
                    tags=tags,
                    match=match,
                )
        except (
            QueryError,
            VaultPathError,
            QueryTimeout,
            RetrievalBlocked,
            FileNotFoundError,
            sqlite3.Error,
        ) as exc:
            return _failure(exc)

    @server.tool(annotations=_READ_ONLY)
    def get_note(
        path: str | None = None,
        note_id: str | None = None,
        section: str | None = None,
        offset: int = 0,
        max_chars: int = 20000,
    ) -> dict:
        """Fetch one indexed note by vault-relative path or note id. Binary files are not returned."""
        try:
            with open_service() as (_settings, service):
                if service is None:
                    return _missing()
                return service.get_note(
                    path=path,
                    note_id=note_id,
                    section=section,
                    offset=offset,
                    max_chars=max_chars,
                )
        except (
            QueryError,
            VaultPathError,
            QueryTimeout,
            RetrievalBlocked,
            FileNotFoundError,
            sqlite3.Error,
        ) as exc:
            return _failure(exc)

    @server.tool(annotations=_READ_ONLY)
    def search_by_topic(
        topic: str | None = None,
        kind: str = "auto",
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """List notes by tag, folder domain, or type, or list those topics when topic is omitted."""
        try:
            with open_service() as (_settings, service):
                if service is None:
                    return _missing()
                return service.search_by_topic(topic, kind=kind, limit=limit, offset=offset)
        except (
            QueryError,
            VaultPathError,
            QueryTimeout,
            RetrievalBlocked,
            FileNotFoundError,
            sqlite3.Error,
        ) as exc:
            return _failure(exc)

    @server.tool(annotations=_READ_ONLY)
    def get_knowledge_status() -> dict:
        """Report index coverage, skipped files, staleness, and evidence-status counts."""
        try:
            with open_service() as (_settings, service):
                if service is None:
                    capabilities = assert_fts_capabilities()
                    payload = {
                        "index_missing": True,
                        "documents": 0,
                        "stale_files": None,
                        "sqlite_version": capabilities["sqlite_version"],
                        "tokenizers": capabilities["tokenizers"],
                        "server_version": __version__,
                    }
                    payload.update(missing_index_details())
                    return payload
                return service.get_knowledge_status()
        except (QueryTimeout, FileNotFoundError, sqlite3.Error) as exc:
            return _failure(exc)

    return server
