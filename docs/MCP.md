# MCP and FTS5 index

`llm-wiki` 0.3.0 adds a derived SQLite FTS5 index and a read-only local stdio MCP server. Markdown files stay the source of truth. The server cannot edit notes, write the index, or run commands.

Indexing and serving are separate processes. The server does not refresh the database on startup. After notes change, run `llm-wiki index` again. `get_knowledge_status` reports stale files until you do.

## Requirements

| Requirement | Detail |
| --- | --- |
| Python | 3.11 or 3.12. Package metadata allows `>=3.11`. |
| OS | Windows and Linux. Windows was exercised in this release's local test run. Linux is covered by the repository CI job on `ubuntu-latest`. |
| SQLite | The interpreter's `sqlite3` module must include FTS5 with the `porter unicode61` tokenizer and the `trigram` tokenizer. CPython official builds include both. `llm-wiki mcp` exits with status 2 when either tokenizer is missing. |
| Install | [Checksum-verified v0.3.0 wheel](FIRST_RUN.md), or `python -m pip install -e .` at the exact `v0.3.0` tag. Not on PyPI. |

The index is a cache. Deleting the `.sqlite` file and its `-wal` / `-shm` sidecars drops that cache. It is ordinary deletion, not secure erasure.

## Configure include and exclude

Copy the packaged limits into a TOML file and point `--config` at it. `LLM_WIKI_CONFIG` is also read when `--config` is omitted.

```toml
include = ["**"]
exclude = ["inbox/**", "templates/**"]

max_file_bytes = 2000000
max_query_chars = 256
max_terms = 16
max_search_limit = 25
default_search_limit = 10
max_topic_limit = 50
default_topic_limit = 20
max_note_chars = 60000
default_note_chars = 20000
excerpt_chars = 400
max_response_bytes = 65536
query_timeout_ms = 2000
section_chunk_chars = 4000
short_cjk_row_cap = 50
authoritative_statuses = []
```

The walker always skips `.obsidian`, `.git`, `.trash`, and every other dot-folder. A config file cannot turn those back on.

Two frontmatter flags are honored:

- `llm_wiki_index: false` or `kevbrain_index: false` opts a note out of retrieval. The second name is the original field and remains valid.
- `llm_wiki_plain_text: true` or `kevbrain_plain_text: true` marks a restricted-replica note whose body is indexed as one section.

Notes that match supplementary secret patterns (private keys, common API-token shapes, assigned passwords, and a few identifier shapes) are not served.

## Index

```bash
llm-wiki index --vault /path/to/vault --db /path/to/wiki.sqlite --rebuild
```

For a library created using `llm-wiki init`, index only its `wiki/` directory, not the library root containing `raw/`. `--db` must not live inside the vault. Omit `--rebuild` to refresh incrementally. The database, sidecars, and local overrides should stay out of Git. This repository ignores `*.sqlite` and `overrides.local.toml`.

## Serve

```bash
export LLM_WIKI_VAULT=/path/to/vault
export LLM_WIKI_INDEX=/path/to/wiki.sqlite
llm-wiki mcp
```

On Windows PowerShell:

```powershell
$env:LLM_WIKI_VAULT = "C:\path\to\vault"
$env:LLM_WIKI_INDEX = "C:\path\to\wiki.sqlite"
llm-wiki mcp
```

`KEVBRAIN_VAULT`, `KEVBRAIN_INDEX`, and `KEVBRAIN_CONFIG` are accepted aliases for existing private launchers.

**Development branch only:** the explicit `mcp --vault ... --index ...` flags, `doctor` command and detailed status reasons below are present on `main` after the v0.3.0 release, not in the tagged wheel. Released v0.3.0 users must use the environment variables above; see the [Windows Cursor walkthrough](FIRST_RUN.md). Some MCP clients start the process without the configured environment table. Pass the same paths as CLI flags so retrieval does not depend on that table:

```bash
llm-wiki mcp --vault /path/to/vault --index /path/to/wiki.sqlite
```

`index_missing` does not always mean the SQLite file was deleted. `get_knowledge_status` and search errors include `reason`: `paths_unconfigured`, `index_file_missing`, or `index_unreadable`. `llm-wiki doctor` prints the resolved paths and document count without note text.

### Tools

All four tools are read-only:

- `search_knowledge`
- `get_note`
- `search_by_topic`
- `get_knowledge_status`

Results include status and an evidence note. Draft, review, and deferred notes can be searched, and the evidence note says when a status is not authoritative. Stale, deleted, excluded, sensitive, and opted-out notes are not served.

`--synthetic` serves a built-in in-memory demo and ignores vault and database paths. It is for client discovery, not for personal notes.

## Codex

The following command-line flag configuration is for the development branch on `main`. For the released v0.3.0 wheel, use `args = ["mcp"]` plus the environment table shown below. The release's Codex configuration is documented but was not desktop-tested.

Add a server to the user's Codex config. Replace the paths. Do not point this at a vault you do not intend the model to read.

```toml
[mcp_servers.llm-wiki]
command = "llm-wiki"
args = ["mcp", "--vault", "/path/to/vault", "--index", "/path/to/wiki.sqlite"]

[mcp_servers.llm-wiki.env]
LLM_WIKI_VAULT = "/path/to/vault"
LLM_WIKI_INDEX = "/path/to/wiki.sqlite"
```

If `llm-wiki` is not on `PATH`, set `command` to the virtualenv interpreter and use `args = ["-m", "llm_wiki.knowledge", "--vault", "/path/to/vault", "--index", "/path/to/wiki.sqlite"]`.

## Cursor

The configuration below uses development-branch arguments. For the released v0.3.0 wheel, use the environment-only [Windows Cursor configuration](FIRST_RUN.md#4-connect-cursor-to-the-local-server). Do not pass the development-only flags to the tagged wheel.

```json
{
  "mcpServers": {
    "llm-wiki": {
      "type": "stdio",
      "command": "llm-wiki",
      "args": ["mcp", "--vault", "/path/to/vault", "--index", "/path/to/wiki.sqlite"],
      "env": {
        "LLM_WIKI_VAULT": "/path/to/vault",
        "LLM_WIKI_INDEX": "/path/to/wiki.sqlite"
      }
    }
  }
}
```

## Restricted replica

`llm-wiki replica` builds a new vault and index from an approved plain-text export and an allowlist manifest. Unapproved `.txt` records are refused. The replica database must not live inside the replica vault or the export directory.

```bash
llm-wiki replica \
  --export /path/to/export \
  --manifest /path/to/manifest.json \
  --replica /path/to/replica-vault \
  --db /path/to/replica.sqlite \
  --config /path/to/replica.toml
```

Serve that replica with:

```bash
llm-wiki mcp \
  --replica-vault /path/to/replica-vault \
  --replica-index /path/to/replica.sqlite \
  --replica-manifest /path/to/manifest.json \
  --replica-config /path/to/replica.toml
```

Paths under `LLM_WIKI_PROTECTED_ROOTS` (a path-separator list) are refused as replica roots. The public package does not embed a personal vault path.

## Privacy

Local stdio keeps the server process on this machine. If the MCP client sends tool results to a cloud model, the retrieved note text leaves the machine. Do not index secrets or patient identifiers. User vaults, indexes, and `overrides.local.toml` are local runtime files, not framework source.
