# Privacy boundaries

KevLLM Wiki stores the user's library on their machine. The public framework repository is not a place to store that library.

## What stays local

- `wiki/` is canonical Markdown.
- `raw/` holds source copies. Ingest does not modify the original file outside the library.
- `work/` can contain an ingest manifest with the local path of an input file.
- `derived/` and the SQLite index are rebuildable. They can still contain fragments of source text.
- Deleting the `.sqlite` file and its sidecars drops the cache. That is ordinary deletion, not secure erasure.

Do not commit `raw/`, `wiki/`, `work/`, `derived/`, `.env`, credentials, or database files.

## What the server will not do

The stdio server reads the index. It does not edit notes, write the index, or run shell commands. It does not upload the library.

Do not index secrets, passwords, tokens, private keys, or patient identifiers. Notes that match those patterns are withheld from retrieval, and that filter is not a reason to put secrets in the library.

`LLM_WIKI_PROTECTED_ROOTS` is an optional path-separator list of roots that replica mode refuses. The public package does not embed a personal path. Set it only when the user supplies the paths.

## What can still leave the machine

`summarize` and `query` in the CLI are local and do not call a model.

If the user's MCP client sends a tool result to a hosted chat model, the retrieved note text leaves the machine. Say that before the first search against a real library. Do not add a second upload step, a webhook, or a remote index.

Optional OCR, when the user installs it separately, runs locally. The first model-weight download can use the network. This skill does not install OCR.

## Examples

Use synthetic titles such as Project Alpha, Example Research Note, and Sample Paper. Do not copy a real library into a bug report. Describe the command, the software version, and a synthetic file.
