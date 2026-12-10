# GitHub Release preview

Not published. Tag `v0.3.0` remains `5fec182e352ee6fb80c04c47fd1a9740dfb9cb89`.

## Title

kevllm-wiki v0.3.0

## Target

Existing annotated tag `v0.3.0`. Do not create a new tag. Do not attach artifacts built from `main`.

## Assets

- `llm_wiki-0.3.0-py3-none-any.whl`
- `llm_wiki-0.3.0.tar.gz`
- `SHA256SUMS.txt`

Local copies, built from that tag, are in `dist/v0.3.0/` (gitignored).

```text
ba244c12ca75a8335b9f51768c1e2fe486592f22f4a7d00000e6e4c9cd448024  llm_wiki-0.3.0-py3-none-any.whl
b80a4b640491461fda17f0d76df69d89d916d3a1a85ea0784c73726965309bf1  llm_wiki-0.3.0.tar.gz
```

The wheel SHA-256 above was computed on the local tag build. The GitHub download URL was not fetched. Do not describe that URL as verified until a fresh install from the published asset succeeds.

## Release body

`llm-wiki` 0.3.0 keeps the v0.2.0 ingest, review, and keyword-search CLI, and adds a local read-only knowledge index.

### Added

- SQLite FTS5 indexing with the Porter unicode61 tokenizer and a trigram index.
- `llm-wiki index` builds or refreshes that index. It does not start the server.
- `llm-wiki mcp` serves four read-only tools over local stdio: `search_knowledge`, `get_note`, `search_by_topic`, and `get_knowledge_status`.
- Live freshness and file-eligibility checks before a note is returned.
- Configurable include and exclude rules. Dot-folders, including `.obsidian`, `.git`, and `.trash`, stay excluded.
- `llm-wiki replica` builds a verified restricted replica from an approved plain-text export.
- Generic `LLM_WIKI_VAULT`, `LLM_WIKI_INDEX`, and `LLM_WIKI_CONFIG` settings. The earlier `KEVBRAIN_*` names remain accepted aliases.

### Unchanged

- `init`, `ingest`, `list`, `search`, `open`, `summarize`, `link`, `check`, `query`, `lint`, and `review`.
- Quality-gated PDF, DOCX, and PPTX extraction.
- Optional local OCR via the `ocr` extra from a checkout. OCR is not in the base wheel.
- Markdown files remain canonical. The SQLite file is a derived cache.

### Requirements

- Python 3.11 or 3.12. Package metadata allows `>=3.11`. macOS and Python 3.13+ were not verified for this release.
- SQLite FTS5 with Porter and trigram support, as shipped by official CPython builds.
- Windows was tested locally for this release candidate. Linux is covered by the existing Ubuntu CI jobs on Python 3.11 and 3.12.

### Install

This release is not on PyPI. Install the attached wheel:

```bash
python -m pip install llm_wiki-0.3.0-py3-none-any.whl
```

Verify SHA-256 `ba244c12ca75a8335b9f51768c1e2fe486592f22f4a7d00000e6e4c9cd448024` before installing.

From the `v0.3.0` tag, `python -m pip install .` is the source install. Index the canonical notes directory and keep the database outside it:

```bash
llm-wiki index --vault /path/to/vault --db /path/to/wiki.sqlite --rebuild
llm-wiki mcp
```

### Not in this release

- A PyPI publication.
- OCR for image-only DOCX or PPTX.
- Vector or semantic search.
- A web or terminal review UI.
- Cloud storage.

The later `main` commit `50fb54c3` updates the README only. It is not inside this tag.
