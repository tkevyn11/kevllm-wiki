"""Command-line entry points. Indexing and serving are separate processes."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from llm_wiki.knowledge.config import load_settings
from llm_wiki.knowledge.index_store import (
    FtsCapabilityError,
    IndexIntegrityError,
    assert_fts_capabilities,
    connect_readonly,
    index_vault,
)
from llm_wiki.knowledge.output_guard import OutputContext, manual_index_set, preflight_outputs
from llm_wiki.knowledge.runlock import WriterLock
from llm_wiki.knowledge.search import QueryError
from llm_wiki.knowledge.server import build_server
from llm_wiki.knowledge.service import KnowledgeService
from llm_wiki.knowledge.replica_boundary import (
    ReplicaBoundaryError,
    disable_replica_context,
    enable_replica_context,
    open_verified_replica,
)
from llm_wiki.knowledge.restricted_replica import ReplicaBuildError, build_restricted_replica
from llm_wiki.knowledge.synthetic_boundary import enable_synthetic_mode


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s %(name)s %(message)s",
    )


def main_index(argv: list[str] | None = None) -> int:
    _configure_logging()
    parser = argparse.ArgumentParser(prog="llm-wiki index")
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--wait", type=float, default=0)
    args = parser.parse_args(argv)
    try:
        context = OutputContext.from_vault(args.vault)
        preflight_outputs(context, manual_index_set(args.db))
        lock = WriterLock(args.db, context)
        acquired = lock.acquire(wait_seconds=max(0.0, args.wait))
    except (OSError, ValueError):
        print("refusing to write inside the vault", file=sys.stderr)
        return 2
    if not acquired:
        print("index writer is busy", file=sys.stderr)
        return 75
    try:
        try:
            stats = index_vault(
                args.vault,
                args.db,
                rebuild=args.rebuild,
                config_path=args.config,
            )
        except FtsCapabilityError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except (IndexIntegrityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(stats, ensure_ascii=False))
        return 0
    finally:
        lock.release()


def main_search(argv: list[str] | None = None) -> int:
    """Dev helper. Opens the index read-only and prints one search result."""
    _configure_logging()
    parser = argparse.ArgumentParser(prog="llm-wiki fts")
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--query", required=True)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    try:
        context = OutputContext.from_vault(args.vault)
    except ValueError:
        print("config_invalid", file=sys.stderr)
        return 2
    settings = load_settings(vault=args.vault, index_path=args.db)
    try:
        connection = connect_readonly(args.db, context)
    except FileNotFoundError:
        print("index_missing", file=sys.stderr)
        return 1
    except ValueError:
        print("refusing to open an unsafe index path", file=sys.stderr)
        return 2
    try:
        payload = KnowledgeService(settings, connection).search_knowledge(args.query, limit=args.limit)
    except QueryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        connection.close()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def main_mcp(argv: list[str] | None = None) -> None:
    _configure_logging()
    parser = argparse.ArgumentParser(prog="llm-wiki mcp")
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Serve the built-in in-memory demo index. Vault and database paths are ignored.",
    )
    parser.add_argument("--replica-vault", type=Path, help="Verified restricted replica vault root.")
    parser.add_argument("--replica-index", type=Path, help="Verified restricted replica SQLite index.")
    parser.add_argument("--replica-manifest", type=Path, help="Allowlist manifest for the replica.")
    parser.add_argument("--replica-config", type=Path, help="Optional TOML config for replica mode.")
    args = parser.parse_args(argv)
    replica_requested = any(
        value is not None
        for value in (args.replica_vault, args.replica_index, args.replica_manifest, args.replica_config)
    )
    if args.synthetic and replica_requested:
        print("refusing mixed synthetic and replica mode", file=sys.stderr)
        raise SystemExit(2)
    if args.synthetic:
        enable_synthetic_mode()
    elif replica_requested:
        missing = [
            name
            for name, value in (
                ("--replica-vault", args.replica_vault),
                ("--replica-index", args.replica_index),
                ("--replica-manifest", args.replica_manifest),
            )
            if value is None
        ]
        if missing:
            print(f"replica mode requires {', '.join(missing)}", file=sys.stderr)
            raise SystemExit(2)
        try:
            _settings, _connection, replica = open_verified_replica(
                vault=args.replica_vault,
                index_path=args.replica_index,
                manifest_path=args.replica_manifest,
                config_path=args.replica_config,
            )
            _connection.close()
        except ReplicaBoundaryError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(2) from exc
        enable_replica_context(replica)
    try:
        assert_fts_capabilities()
    except FtsCapabilityError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    try:
        build_server().run(transport="stdio")
    finally:
        disable_replica_context()


def main_replica_build(argv: list[str] | None = None) -> int:
    _configure_logging()
    parser = argparse.ArgumentParser(prog="llm-wiki replica")
    parser.add_argument("--export", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--replica", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build_restricted_replica(
            export_dir=args.export,
            manifest_path=args.manifest,
            replica_root=args.replica,
            database=args.db,
            config_path=args.config,
            rebuild=args.rebuild or True,
        )
    except ReplicaBuildError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "manifest_id": result.manifest.manifest_id,
                "manifest_digest": result.manifest.manifest_digest,
                "copied_paths": list(result.copied_paths),
                "indexed_documents": result.indexed_documents,
                "verified": result.verified,
                "replica_root": str(result.replica_root),
                "database": str(result.database),
            },
            ensure_ascii=False,
        )
    )
    return 0
