# Index and read-only MCP

Indexing and serving are separate. The server does not refresh the database on startup and cannot edit notes, write the index, or run commands.

Ask before creating the database or editing a client config.

## Build the index outside the library

From the library directory created in [library.md](library.md), index the canonical `wiki/` folder and put the database outside that folder:

```bash
llm-wiki index --vault wiki --db ../wiki.sqlite --rebuild
```

`--db` must not live inside `--vault`. The command exits 2 and prints `refusing to write inside the vault` when it does. Omit `--rebuild` to refresh incrementally. Keep the `.sqlite` file and its `-wal` and `-shm` sidecars out of Git.

Indexing the library root instead of `wiki/` also indexes `raw/` and can give the same note id two documents. `get_note` then withholds the note instead of choosing one. A local smoke test on 0.3.0 confirmed `get_note` for `sample-paper` succeeds when `--vault` is `wiki/` and fails closed when the vault is the whole library.

`wiki/index.md` and `wiki/log.md` are not notes in `llm-wiki list`, but the indexer still reads them. A search hit named `index` can be that framework file. Retrieve the user's note by its own note id.

For an existing Markdown or Obsidian folder, pass that folder as `--vault` and put `--db` in a parent directory the user approves. The walker always skips `.obsidian`, `.git`, `.trash`, and every other dot-folder.

Environment variables, when the user wants them set:

- `LLM_WIKI_VAULT` — the vault directory
- `LLM_WIKI_INDEX` — the SQLite path outside that directory
- `LLM_WIKI_CONFIG` — optional TOML include and exclude rules

These values are local paths. Do not print them into a ticket or a remote form. Older `KEVBRAIN_VAULT`, `KEVBRAIN_INDEX`, and `KEVBRAIN_CONFIG` names are accepted aliases. Prefer the `LLM_WIKI_*` names for new setups.

The published 0.3.0 wheel requires the environment variables above. The explicit `mcp --vault/--index` flags and `doctor` are development-candidate features, not available in this pinned release. If the client fails to pass the variables, report the configuration issue; do not try those unsupported commands.

A note can set `llm_wiki_index: false` to opt out. Notes that match private-key, token, or assigned-password patterns are not served.

## Four read-only tools

| Tool | Purpose |
|---|---|
| `search_knowledge` | Keyword search. Results include status and an evidence note. |
| `get_note` | One note by note id, or by a path relative to the indexed vault. |
| `search_by_topic` | Notes by tag, folder domain, or type. |
| `get_knowledge_status` | Coverage, skipped files, and stale files. |

Pass exactly one identifier to `get_note`:

- `note_id` is the id in the note frontmatter, such as `sample-paper`.
- `path` is relative to the indexed vault. When that vault is `wiki/`, use `sample-paper.md`. Do not prefix `wiki/`, because that folder is already the vault root.

Search results include an evidence note. Draft, review, and deferred notes can appear, and that note says the status is not authoritative. Do not treat them as finished. Stale, deleted, excluded, sensitive, and opted-out notes are not served.

After any edit to a note, run `llm-wiki index` again. `get_knowledge_status` reports stale files until that refresh. A healthy index reports `stale_files` of 0.

`llm-wiki mcp --synthetic` serves a built-in in-memory demo and ignores vault and database paths. Use it only to confirm the client can see the four tools. It is not the user's library.

## Codex

Replace the paths. Do not point this at a directory the user did not name.

```toml
[mcp_servers.llm-wiki]
command = "llm-wiki"
args = ["mcp"]

[mcp_servers.llm-wiki.env]
LLM_WIKI_VAULT = "/path/to/vault"
LLM_WIKI_INDEX = "/path/to/wiki.sqlite"
```

If `llm-wiki` is not on `PATH`, set `command` to the virtualenv interpreter and use `args = ["-m", "llm_wiki.knowledge"]`.

## Cursor

```json
{
  "mcpServers": {
    "llm-wiki": {
      "type": "stdio",
      "command": "llm-wiki",
      "args": ["mcp"],
      "env": {
        "LLM_WIKI_VAULT": "/path/to/vault",
        "LLM_WIKI_INDEX": "/path/to/wiki.sqlite"
      }
    }
  }
}
```

On Windows PowerShell, set the variables for a terminal session with `$env:LLM_WIKI_VAULT` and `$env:LLM_WIKI_INDEX`.

Cursor on Windows with Python 3.12 has called all four tools against a synthetic library. The server reported version 0.3.0, a healthy index, and zero stale files. The retrieved text matched the source note, and the inspected library hashes did not change. The Codex block above is the documented setup and has not had that desktop test.

## Restricted replica

`llm-wiki replica` builds a new vault from an approved plain-text export and an allowlist manifest. Unapproved records are refused. The replica database must not live inside the replica vault or the export directory. Skip this unless the user explicitly asks.
