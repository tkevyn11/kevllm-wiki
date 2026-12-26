# LLM-Wiki Quickstart

Use a separate folder for your notes. This repository is the framework, not the library. New users should start with the [v0.3.1 synthetic retrieval walkthrough](FIRST_RUN_v0.3.1.md), which includes a verified release wheel, explicit sample and Cursor configuration.

## 1) Install the framework

For source installation of v0.3.1, check out the exact release tag in a new directory (not an existing checkout with local changes):

```bash
git clone --branch v0.3.1 --depth 1 https://github.com/tkevyn11/kevllm-wiki.git
cd kevllm-wiki
```

From that checkout:

```bash
python -m venv .venv
```

Activate it (`source .venv/bin/activate`, or `.venv\Scripts\Activate.ps1` on Windows), then:

```bash
pip install -e ".[dev]"
llm-wiki --help
```

Base use without the dev tools is `pip install -e .`. Version 0.3.1 is **not on PyPI**: install the checksum-verified release wheel as shown in [First run](FIRST_RUN_v0.3.1.md), or install this exact tagged checkout. Optional local OCR is the `ocr` extra: `pip install -e ".[ocr]"` from this checkout. PaddlePaddle 3.x is a separate engine and is not installed by that extra. OCR is not required for the commands below. See [EXTRACTION.md](EXTRACTION.md).

## 2) Create a workspace

```bash
cd ..
mkdir my-knowledge
cd my-knowledge
llm-wiki init
```

`init` creates `raw/`, `wiki/`, `work/`, `docs/`, and `schema/`. Running it again does not overwrite starter files you have edited.

## 3) Ingest a local file

Download or copy the fictional [sample-paper.md](examples/sample-paper.md) into a separate local folder first, and replace the example path below. Ingest it once.

```bash
llm-wiki ingest /absolute/path/to/sample-paper.md
llm-wiki list
llm-wiki search "distributed systems"
```

Ingest copies the file into `raw/` and writes a new note under `wiki/`. Ingesting the same filename again creates a suffixed copy such as `sample-paper-2`, and leaves the first note unchanged.

## 4) Open, summarize, link, check

```bash
llm-wiki open project-alpha
llm-wiki summarize project-alpha --write
llm-wiki link project-alpha example-research-note
llm-wiki check
llm-wiki lint
llm-wiki query "distributed systems"
```

`open` uses an existing filesystem path before a note id. `summarize` is local only. `query` prints a citation-backed answer from notes already in `wiki/`.

Extracts that the quality gate marks `review` stay out of `wiki/` until you accept them:

```bash
llm-wiki ingest path/to/short-note.txt --extract
llm-wiki review list
llm-wiki review approve <review-id>
```

`llm-wiki review reject <review-id>` records a refusal and does not create a note.

The library flag is uppercase `-C` / `--library`. `-c` is not accepted.

## 5) Index and serve MCP

The keyword `search` command does not use SQLite. The FTS5 index is a separate cache, and it must not live inside the vault:

```bash
llm-wiki index --vault wiki --db ../wiki.sqlite --rebuild
```

Run the index command from your initialized library root. Index **only `wiki/`**, not `.`: the latter may include raw and canonical copies and duplicate note IDs. Set `LLM_WIKI_VAULT` to the absolute path of `wiki/` and `LLM_WIKI_INDEX` to the absolute path of the database, then run `llm-wiki mcp`. The tools are `search_knowledge`, `get_note`, `search_by_topic`, and `get_knowledge_status`. See [MCP.md](MCP.md).

## If something fails

- Exit `2` and `Input not found`: the file or folder path is wrong.
- Exit `2` and `Only local mode is currently implemented`: `summarize --mode` was not `local`.
- Exit `4` and `Target not found`: the note id or path does not resolve.
- Exit `3` and `Check failed`: fix frontmatter, duplicate ids, or broken wiki links.

See [USER_GUIDE.md](USER_GUIDE.md), [CLI_SPEC.md](CLI_SPEC.md), [MCP.md](MCP.md), and [PRIVACY.md](PRIVACY.md).
