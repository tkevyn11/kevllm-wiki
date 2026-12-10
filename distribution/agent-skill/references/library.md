# Local knowledge library

KevLLM Wiki the framework and the user's notes are different directories. `init` exits 2 inside the framework checkout. Create the library somewhere else the user names.

Ask before creating the directory or ingesting files.

## Create

```bash
mkdir my-knowledge
cd my-knowledge
llm-wiki init
```

`init` creates `raw/`, `wiki/`, `work/`, `docs/`, and `schema/`. Running it again does not overwrite starter files the user has edited. The library flag is uppercase `-C` / `--library`. Lowercase `-c` is not accepted.

`wiki/` is canonical Markdown. `raw/` holds source copies. `work/` and `derived/` are disposable processing output. Deleting `wiki/` destroys canonical notes.

## Ingest

Plain Markdown can be copied straight in:

```bash
llm-wiki ingest path/to/sample-paper.md
llm-wiki list
llm-wiki search "distributed systems"
```

A synthetic file is enough for a first run:

```markdown
# Project Alpha

Distributed systems notes for a synthetic example.
```

Ingest copies the file into `raw/` and writes a note under `wiki/`. The same filename again creates a suffixed note and leaves the first note unchanged.

`llm-wiki search` is file keyword search. It does not read the SQLite index.

## Quality gate and review

```bash
llm-wiki ingest path/to/short-note.txt --extract
llm-wiki review list
llm-wiki review show <review-id>
llm-wiki review approve <review-id>
llm-wiki review reject <review-id>
```

`--extract` promotes only text the quality gate marks clean. Items marked `review` stay out of `wiki/` until the user approves. Reject records a refusal and does not create a note. Ask before approve or reject.

Optional flags the user may request: `--type`, `--title`, `--id`, `--no-summarize`. `--ocr` requires `--extract` and an OCR extra this skill does not install.

## Maintenance commands

```bash
llm-wiki open project-alpha
llm-wiki summarize project-alpha --write
llm-wiki link project-alpha example-research-note
llm-wiki check
llm-wiki lint
llm-wiki query "distributed systems"
```

`summarize` and `query` are local. They do not call a model. `summarize --mode` accepts only `local`. `query` answers from notes already in `wiki/`. `--save` writes a query note only when the user asks.

`wiki/index.md` and `wiki/log.md` are framework files, not notes.
