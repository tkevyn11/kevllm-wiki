"""Indexing, retrieval, stdio MCP, exclusion, and restricted-replica checks.

Fixtures are synthetic. These tests do not open a personal vault.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import anyio
import pytest
import yaml
from mcp import Client, StdioServerParameters
from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.knowledge.index_store import index_vault
from llm_wiki.knowledge.restricted_replica import ReplicaBuildError, build_restricted_replica
from llm_wiki.knowledge.server import build_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "replica"
runner = CliRunner()


def _note(root: Path, rel: str, body: str, **frontmatter: object) -> None:
    defaults: dict[str, object] = {
        "id": Path(rel).stem,
        "title": Path(rel).stem,
        "type": "concept",
        "created": "2026-01-01",
        "updated": "2026-01-02",
        "status": "review",
        "tags": ["demo"],
        "sources": ["fixture"],
    }
    defaults.update(frontmatter)
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.safe_dump(defaults, sort_keys=False, allow_unicode=True)
    path.write_text(f"---\n{dumped}---\n\n{body}", encoding="utf-8", newline="\n")


def _payload(result) -> dict:
    data = getattr(result, "structured_content", None)
    if isinstance(data, dict):
        return data
    content = getattr(result, "content", None) or []
    if content and getattr(content[0], "text", None):
        return json.loads(content[0].text)
    raise AssertionError(repr(result))


def _child_env(**overrides: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "PATHEXT": os.environ.get("PATHEXT", ""),
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
    }
    env.update(overrides)
    return env


def test_cli_help_keeps_v02_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    for cmd in ("init", "ingest", "list", "search", "open", "summarize", "link", "check", "query", "lint"):
        assert cmd in result.output
    for cmd in ("index", "mcp", "replica", "doctor"):
        assert cmd in result.output


def test_index_and_four_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "uniqueportablenote appears only in alpha.")
    _note(vault, "notes/beta.md", "another topic about canals.", tags=["canals"])
    database = tmp_path / "index.sqlite"
    stats = index_vault(vault, database, rebuild=True)
    assert stats["documents"] == 2
    monkeypatch.setenv("LLM_WIKI_VAULT", str(vault))
    monkeypatch.setenv("LLM_WIKI_INDEX", str(database))

    async def run():
        async with Client(build_server()) as client:
            listed = await client.list_tools()
            found = await client.call_tool("search_knowledge", {"query": "uniqueportablenote"})
            note = await client.call_tool("get_note", {"note_id": "alpha"})
            topic = await client.call_tool("search_by_topic", {"topic": "canals", "kind": "tag"})
            status = await client.call_tool("get_knowledge_status", {})
            return listed, found, note, topic, status

    listed, found, note, topic, status = anyio.run(run)
    names = sorted(tool.name for tool in listed.tools)
    assert names == ["get_knowledge_status", "get_note", "search_by_topic", "search_knowledge"]
    for tool in listed.tools:
        dumped = tool.annotations.model_dump(by_alias=True)
        assert dumped["readOnlyHint"] is True
        assert dumped["destructiveHint"] is False
    assert _payload(found)["results"][0]["note_id"] == "alpha"
    assert _payload(note)["found"] is True
    assert any(item["note_id"] == "beta" for item in _payload(topic)["results"])
    assert _payload(status)["stale_files"] == 0
    assert _payload(status)["documents"] == 2


def test_stdio_cli_paths_work_without_client_env(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "clipathnote appears only in alpha.")
    database = tmp_path / "index.sqlite"
    index_vault(vault, database, rebuild=True)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "llm_wiki.cli", "mcp", "--vault", str(vault), "--index", str(database)],
        env=_child_env(),
        cwd=str(tmp_path),
    )

    async def run():
        async with Client(params) as client:
            status = await client.call_tool("get_knowledge_status", {})
            found = await client.call_tool("search_knowledge", {"query": "clipathnote"})
            return status, found

    status, found = anyio.run(run)
    assert _payload(status)["index_missing"] is False
    assert _payload(status)["server_version"] == "0.3.1"
    assert _payload(found)["results"][0]["note_id"] == "alpha"


def test_stdio_missing_paths_explain_unconfigured_client(tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "llm_wiki.knowledge"],
        env=_child_env(),
        cwd=str(tmp_path),
    )

    async def run():
        async with Client(params) as client:
            status = await client.call_tool("get_knowledge_status", {})
            search = await client.call_tool("search_knowledge", {"query": "clipathnote"})
            return status, search

    status, search = anyio.run(run)
    status_payload = _payload(status)
    search_payload = _payload(search)
    assert status_payload["index_missing"] is True
    assert status_payload["reason"] == "paths_unconfigured"
    assert search_payload["error"] == "index_missing"
    assert search_payload["reason"] == "paths_unconfigured"
    assert "LLM_WIKI_VAULT" in search_payload["hint"]
    assert "LLM_WIKI_INDEX" in search_payload["hint"]


def test_doctor_reports_resolved_paths_without_note_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "doctorsecretnote must not appear in doctor output.")
    database = tmp_path / "index.sqlite"
    index_vault(vault, database, rebuild=True)
    monkeypatch.setenv("LLM_WIKI_VAULT", str(vault))
    monkeypatch.setenv("LLM_WIKI_INDEX", str(database))
    from llm_wiki.knowledge.cli import main_doctor

    assert main_doctor(["--vault", str(vault), "--index", str(database)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["index_missing"] is False
    assert report["documents"] == 1
    assert "doctorsecretnote" not in json.dumps(report)


def test_stdio_client_retrieves_sample_note(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "stdiozebra appears in the sample vault.")
    database = tmp_path / "index.sqlite"
    index_vault(vault, database, rebuild=True)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "llm_wiki.knowledge"],
        env=_child_env(LLM_WIKI_VAULT=str(vault), LLM_WIKI_INDEX=str(database)),
    )

    async def run():
        async with Client(params) as client:
            result = await client.call_tool("search_knowledge", {"query": "stdiozebra"})
            return result

    payload = _payload(anyio.run(run))
    assert payload["results"][0]["note_id"] == "alpha"


def test_excluded_and_sensitive_notes_are_not_served(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/visible.md", "visibletoken stays searchable.")
    _note(vault, "secret/hidden.md", "hiddentoken must not be retrieved.")
    _note(vault, "notes/leaky.md", "api_key=supersecretvalue must not be served.")
    config = tmp_path / "index.toml"
    config.write_text(
        (ROOT / "src" / "llm_wiki" / "knowledge" / "default.toml").read_text(encoding="utf-8").replace(
            "exclude = []",
            'exclude = ["secret/**"]',
        ),
        encoding="utf-8",
    )
    database = tmp_path / "index.sqlite"
    index_vault(vault, database, rebuild=True, config_path=config)
    from llm_wiki.knowledge.config import load_settings
    from llm_wiki.knowledge.index_store import connect_readonly
    from llm_wiki.knowledge.output_guard import OutputContext
    from llm_wiki.knowledge.service import KnowledgeService

    settings = load_settings(vault=vault, index_path=database, config_path=config)
    connection = connect_readonly(database, OutputContext.from_vault(vault))
    try:
        service = KnowledgeService(settings, connection)
        found = service.search_knowledge("hiddentoken")
        leaked = service.search_knowledge("supersecretvalue")
        visible = service.search_knowledge("visibletoken")
    finally:
        connection.close()
    assert found["results"] == []
    assert leaked["results"] == []
    assert visible["results"]
    blob = json.dumps({"found": found, "leaked": leaked})
    assert "hiddentoken" not in blob
    assert "supersecretvalue" not in blob


def test_restricted_replica_indexes_only_approved_record(tmp_path: Path) -> None:
    export = tmp_path / "export"
    shutil.copytree(FIXTURE / "records", export / "records")
    manifest = tmp_path / "manifest.json"
    shutil.copyfile(FIXTURE / "manifest.json", manifest)
    result = build_restricted_replica(
        export_dir=export,
        manifest_path=manifest,
        replica_root=tmp_path / "replica",
        database=tmp_path / "replica.sqlite",
        config_path=FIXTURE / "replica.toml",
        rebuild=True,
    )
    assert result.verified is True
    assert result.indexed_documents == 1
    from llm_wiki.knowledge.replica_boundary import open_verified_replica
    from llm_wiki.knowledge.service import KnowledgeService

    _settings, connection, _verified = open_verified_replica(
        vault=result.replica_root,
        index_path=result.database,
        manifest_path=manifest,
        config_path=FIXTURE / "replica.toml",
    )
    try:
        service = KnowledgeService(_settings, connection)
        found = service.search_knowledge("token-alpha-only")
        missing = service.search_knowledge("token-beta-secret")
    finally:
        connection.close()
    assert found["results"]
    assert missing["results"] == []

    dirty = tmp_path / "dirty-export"
    shutil.copytree(export, dirty)
    (dirty / "records" / "secret-beta.txt").write_text(
        "token-beta-secret must never be indexed.\n",
        encoding="utf-8",
    )
    with pytest.raises(ReplicaBuildError, match="unapproved record"):
        build_restricted_replica(
            export_dir=dirty,
            manifest_path=manifest,
            replica_root=tmp_path / "replica-denied",
            database=tmp_path / "denied.sqlite",
            config_path=FIXTURE / "replica.toml",
            rebuild=True,
        )


def test_llm_wiki_index_command(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "clitoken is indexed by the command.")
    database = tmp_path / "index.sqlite"
    result = runner.invoke(
        app,
        ["index", "--vault", str(vault), "--db", str(database), "--rebuild"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["documents"] == 1
    assert database.is_file()


@pytest.mark.parametrize("bad_kind", ["corrupt", "empty", "wrong_version"])
def test_unreadable_index_doctor_and_mcp_are_safe(tmp_path: Path, bad_kind: str) -> None:
    vault = tmp_path / "vault"
    _note(vault, "notes/alpha.md", "private-looking fictional marker")
    database = tmp_path / "index.sqlite"
    if bad_kind == "corrupt":
        database.write_bytes(b"not a sqlite database")
    elif bad_kind == "empty":
        sqlite3.connect(database).close()
    else:
        index_vault(vault, database, rebuild=True)
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE meta SET value='unexpected' WHERE key='schema_version'")
        connection.close()
    # SQLite may create ephemeral WAL sidecars in read-only mode; the index
    # content and canonical note must not change.
    before = {database: database.read_bytes(), vault / "notes/alpha.md": (vault / "notes/alpha.md").read_bytes()}

    import subprocess
    result = subprocess.run(
        [sys.executable, "-m", "llm_wiki.cli", "doctor", "--vault", str(vault), "--index", str(database)],
        env=_child_env(), cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["reason"] == "index_unreadable"
    assert report["index_missing"] is True
    assert report["documents"] is None
    assert "private-looking fictional marker" not in result.stdout

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "llm_wiki.cli", "mcp", "--vault", str(vault), "--index", str(database)],
        env=_child_env(),
        cwd=str(tmp_path),
    )
    async def run():
        async with Client(params) as client:
            return [
                _payload(await client.call_tool("get_knowledge_status", {})),
                _payload(await client.call_tool("search_knowledge", {"query": "marker"})),
                _payload(await client.call_tool("get_note", {"note_id": "alpha"})),
                _payload(await client.call_tool("search_by_topic", {"topic": "demo"})),
            ]
    results = anyio.run(run)
    assert results[0]["index_missing"] is True
    assert all(item["reason"] == "index_unreadable" for item in results)
    assert all(item["error"] == "index_missing" for item in results[1:])
    assert str(tmp_path) not in json.dumps(results)
    assert "private-looking fictional marker" not in json.dumps(results)
    assert all(path.read_bytes() == data for path, data in before.items())
