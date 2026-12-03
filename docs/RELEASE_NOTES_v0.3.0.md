# Release notes v0.3.0

`llm-wiki` 0.3.0 keeps the v0.2.0 ingest, OCR, review, and keyword-search CLI, and adds a reusable read-only knowledge index.

## Added

- SQLite FTS5 indexing with the Porter unicode61 tokenizer and a trigram index.
- `llm-wiki index` builds or refreshes that index. It does not start the server.
- `llm-wiki mcp` serves four read-only tools over local stdio: `search_knowledge`, `get_note`, `search_by_topic`, and `get_knowledge_status`.
- Live freshness and file-eligibility checks before a note is returned.
- Configurable include and exclude rules. Dot-folders, including `.obsidian`, `.git`, and `.trash`, stay excluded.
- `llm-wiki replica` builds a verified restricted replica from an approved plain-text export.
- Generic `LLM_WIKI_VAULT`, `LLM_WIKI_INDEX`, and `LLM_WIKI_CONFIG` settings. The earlier `KEVBRAIN_*` names remain accepted aliases.

## Unchanged

- `init`, `ingest`, `list`, `search`, `open`, `summarize`, `link`, `check`, `query`, `lint`, and `review`.
- Quality-gated PDF, DOCX, and PPTX extraction.
- Optional local OCR via `llm-wiki[ocr]`.
- Markdown files remain canonical. The SQLite file is a derived cache.

## Requirements

- Python 3.11+ (`requires-python`).
- SQLite FTS5 with Porter and trigram support, as shipped by official CPython builds.
- Dependencies added for this release: `mcp>=2.3.0` and `pathspec>=1.1.1`.

## Install

```bash
python -m pip install -e .
llm-wiki index --vault /path/to/vault --db /path/to/wiki.sqlite --rebuild
llm-wiki mcp
```

See [MCP.md](MCP.md).
