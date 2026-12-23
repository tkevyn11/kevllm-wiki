# Troubleshooting

Ask before retrying a command that writes files.

| Exit | Message or situation | What to do |
|---|---|---|
| 2 | `Input not found` | The file or folder path is wrong. Ask the user for the path again. |
| 2 | `Only local mode is currently implemented` | `summarize --mode` was not `local`. |
| 2 | `init` inside the framework checkout | Create the library in a separate directory. |
| 2 | `refusing to write inside the vault` | Move `--db` outside `--vault`. |
| 2 | Missing Porter or trigram tokenizer | Use an official CPython 3.11 or 3.12 build. |
| 3 | `Check failed` | Fix frontmatter, duplicate ids, or broken wiki links. Run `llm-wiki check`. |
| 4 | `Target not found` | The note id or path does not resolve. Run `llm-wiki list`. |
| 75 | `index writer is busy` | Another index process holds the database. Wait and retry once. |

## MCP reports `index_missing`

The server does not create the database. Check whether the client passed vault and index paths. `llm-wiki doctor --vault PATH --index PATH` prints the resolved paths and document count. If `reason` is `paths_unconfigured`, set `LLM_WIKI_VAULT` and `LLM_WIKI_INDEX` or start MCP with `--vault` and `--index`. If `reason` is `index_file_missing`, run `llm-wiki index`.

## Search finds nothing

`llm-wiki search` reads Markdown files. `search_knowledge` reads the SQLite index. After ingest, build or refresh the index before expecting the MCP tools to see a new note.

## Stale results

`get_knowledge_status` reports `stale_files` greater than 0 after a note changes. Run `llm-wiki index` again without pointing `--db` at a new accidental path. The server does not rebuild on startup.

## Sensitive or excluded notes

A note in a skipped dot-folder, a note with `llm_wiki_index: false`, or a note containing a token-like pattern is not served. Do not paste the note into a remote form to debug it. Use a synthetic file that omits the secret.

## Config

Include and exclude rules belong in a TOML file passed as `--config` or `LLM_WIKI_CONFIG`. A config file cannot turn dot-folders back on.

## Health check

1. `llm-wiki --help` lists `index` and `mcp`.
2. `llm-wiki check` and `llm-wiki lint` exit 0 on the library.
3. `llm-wiki mcp --synthetic` lists four tools: `search_knowledge`, `get_note`, `search_by_topic`, `get_knowledge_status`.
4. Against the real index, `get_knowledge_status` reports `stale_files` of 0 after a refresh.
