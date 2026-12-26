# kevllm-wiki

**A local-first, CLI-first framework for building a Markdown knowledge base and making it searchable by AI agents through read-only MCP.**

kevllm-wiki keeps **Markdown + YAML frontmatter as the long-term source of truth**, with quality-gated document extraction, optional OCR, human review, linking, and validation. Since **v0.3.0**, it also provides a SQLite FTS5 index and **local read-only Model Context Protocol (MCP)** retrieval for Codex, Cursor, and other MCP-capable clients.

> **Current published release:** `v0.3.1`  
> **Status:** Generic framework plus read-only SQLite FTS5 MCP — **COMPLETE**  
> **License:** MIT

[![Available free on Agensi](https://img.shields.io/badge/Agensi-available%20free-0B6E4F?style=flat-square)](https://www.agensi.io/skills/kevllm-wiki-local-ai-knowledge-base)

[MCP setup](docs/MCP.md) · [v0.3.1 release](https://github.com/tkevyn11/kevllm-wiki/releases/tag/v0.3.1) · [Quickstart](docs/QUICKSTART.md) · [User guide](docs/USER_GUIDE.md) · [Architecture](docs/ARCHITECTURE.md) · [Privacy](docs/PRIVACY.md)

## Available free

KevLLM Wiki is free of charge on GitHub and on Agensi.

- **GitHub** is the source of truth. Release [v0.3.1](https://github.com/tkevyn11/kevllm-wiki/releases/tag/v0.3.1) includes the installable wheel and source archive. This version is not published on PyPI.
- **Agensi** distributes the free agent skill [KevLLM Wiki — Local AI Knowledge Base](https://www.agensi.io/skills/kevllm-wiki-local-ai-knowledge-base). The skill teaches an agent how to install and operate this software. It does not replace the repository.

---

## What it does

kevllm-wiki provides a local knowledge workspace that does not require cloud hosting or a vector database. Its **optional SQLite FTS5 index** enables efficient retrieval through the built-in read-only MCP server. Source Markdown stays canonical; the index is rebuildable.

### Core capabilities

- **Local-first knowledge base** — canonical notes remain ordinary Markdown files.
- **CLI-first workflow** — initialize, ingest, list, search, open, summarize, link, validate, query, lint, and review from the terminal.
- **Quality-gated extraction** — extracts readable text from Markdown/text, PDF, DOCX, and PPTX sources.
- **Optional local OCR** — supports standalone images and scanned PDFs through an optional PaddleOCR backend.
- **Human review workflow** — low-confidence extracts stay non-canonical until explicitly approved.
- **Nested notes** — organize `wiki/` into folders without losing search, validation, or linking.
- **Portable provenance** — derived manifests use relative paths and content hashes rather than machine-specific absolute paths.
- **Read-only MCP (v0.3.0)** — `search_knowledge`, `get_note`, `search_by_topic`, and `get_knowledge_status` over a user-specified Markdown/Obsidian vault.
- **SQLite FTS5 retrieval** — Porter and trigram search, incremental indexing, live freshness checks, include/exclude rules, and an optional verified restricted-replica workflow.
- **Privacy-aware by design** — source files, user notes, temporary work, derived indexes, credentials, and OCR output are kept out of the framework's Git history.

---

## Design philosophy

The framework separates canonical knowledge from source material and rebuildable processing artifacts:

```text
source documents
      ↓
    raw/
      ↓
detect → extract → quality gate → optional OCR
      ↓
  derived/
      ↓
 clean ───────────────────────→ wiki/
 review → human review
              ├─ approve ─────→ wiki/
              └─ reject
```

### Workspace layers

| Layer | Purpose |
| --- | --- |
| `raw/` | Original source material and provenance copies |
| `wiki/` | **Canonical** Markdown + YAML knowledge base |
| `work/` | Transient processing state |
| `derived/` | Rebuildable extraction, graph, vector, or semantic outputs |
| `schema/` | Note and workflow conventions |

Deleting `derived/` must never destroy canonical knowledge.

---

## Quickstart

For a first run, follow the [v0.3.1 synthetic retrieval walkthrough](docs/FIRST_RUN_v0.3.1.md). It uses the released, checksum-verified wheel, a disposable library, and a fictional note. No existing vault is needed.

See the [Quickstart](docs/QUICKSTART.md) for source installation and normal library operations. Keep your knowledge workspace in a **separate directory** from the framework checkout.

---

## MCP quickstart (v0.3.1)

Install the [v0.3.1 release wheel](docs/FIRST_RUN_v0.3.1.md) or use the exact `v0.3.1` tag. This release is not on PyPI. Index an existing Markdown/Obsidian vault into a database **outside that vault**:

```bash
llm-wiki index --vault /path/to/vault --db /path/to/wiki.sqlite
```

For a CLI-created library, use its `wiki/` directory as the vault, not the library root containing `raw/`. Start the local stdio MCP server with the same vault and index:

```bash
export LLM_WIKI_VAULT=/path/to/vault
export LLM_WIKI_INDEX=/path/to/wiki.sqlite
llm-wiki mcp
```

In PowerShell, set the environment variables with `$env:LLM_WIKI_VAULT` and `$env:LLM_WIKI_INDEX`. Configure your MCP client to launch `llm-wiki mcp` with those environment variables. The server advertises four read-only tools and **does not rebuild the index automatically**; run `llm-wiki index` again after changes (or schedule an incremental refresh separately).

A verified allowlist-based subset can be created with `llm-wiki replica`. For full CLI arguments, Codex/Cursor examples, exclusion rules, and SQLite requirements, see **[MCP setup](docs/MCP.md)**.

Version 0.3.1 adds explicit local MCP path flags and `llm-wiki doctor`; see [release notes](docs/RELEASE_NOTES_v0.3.1.md). Native Cursor Desktop on Windows was verified; Codex Desktop was not. For v0.3.0 users, retain the [historical first-run guide](docs/FIRST_RUN.md).

## Quality-gated ingestion

The original ingest behavior remains available:

```bash
llm-wiki ingest path/to/file
```

The v0.2 quality-gated path is opt-in:

```bash
llm-wiki ingest path/to/file --extract
```

Extraction results are classified as:

```text
clean
review
reject
ocr_needed
skip
error
```

Only `clean` content is promoted automatically into `wiki/`.

### Optional OCR

Install the OCR extras for image and scanned-PDF recognition:

```bash
python -m pip install -e ".[ocr]"
```

PaddlePaddle is installed separately according to the platform/CPU/GPU configuration described in [docs/EXTRACTION.md](docs/EXTRACTION.md).

Then run:

```bash
llm-wiki ingest scan.pdf --extract --ocr
```

OCR runs locally after the required models are available. First-time model setup may require network access; source documents are not uploaded to an OCR API.

---

## Human review

Items classified as `review` remain in `derived/` and do not become canonical notes automatically.

```bash
llm-wiki review list
llm-wiki review show <review-id>
llm-wiki review approve <review-id>
llm-wiki review reject <review-id>
```

Approval is explicit, provenance is preserved, and repeated/conflicting decisions are handled safely.

---

## CLI

The v0.3.0 CLI preserves the v0.2 commands and adds `index`, `mcp`, and `replica`:

```text
init
ingest
list
search
open
summarize
link
check
query
lint
review
index
mcp
replica
```

`search` remains the file keyword search from v0.2. `index` builds a separate SQLite FTS5 index. `mcp` serves that index read-only. `replica` builds a verified restricted subset. See [MCP](docs/MCP.md).

See [docs/CLI_SPEC.md](docs/CLI_SPEC.md) for the command contract and exit-code behavior.

---

## Local-first does not mean "no AI"

The framework is intentionally useful **before** adding heavier AI infrastructure. Markdown remains canonical, while future retrieval, graph, vector, semantic, or agent layers can be generated from it as disposable/rebuildable representations.

Optional integrations must not replace the underlying knowledge files as the source of truth.

---

## Privacy model

User workspaces should live outside the framework repository.

The public Git repository intentionally excludes runtime/private data such as:

```text
raw/
wiki/
work/
derived/
.env
credentials
OCR output
generated indexes
local databases
IDE-specific state
```

Generated/derived data may contain fragments of source material, so it should be handled with the same privacy expectations as the original content.

See [docs/PRIVACY.md](docs/PRIVACY.md).

---

## Current scope

### v0.2.0 — Generic Framework MVP

Implemented:

- Markdown/YAML canonical note model
- local CLI workflow
- text/Markdown/PDF/DOCX/PPTX extraction
- quality gates
- optional image + scanned-PDF OCR
- explicit review/approval/rejection
- nested canonical notes
- portable derived manifests/events
- local keyword search and query
- linking, integrity checks, and linting
- safer framework/workspace separation
- CI, packaging, contribution, security, and release documentation

### v0.3.0 — SQLite FTS5 + read-only MCP

Implemented:

- Incremental indexing of Markdown vaults into rebuildable SQLite FTS5 (Porter and trigram)
- Read-only local stdio MCP with four retrieval/status tools
- Configurable indexed folders and live eligibility/freshness checks
- Verified restricted-replica generation and retrieval
- Backward compatibility with the v0.2 CLI

### Deferred / future

Not part of v0.3.0:

- OCR for image-only DOCX/PPTX
- vector/semantic search
- GBrain/Semantica-style intelligence layers
- web or TUI interfaces
- cloud-hosted knowledge storage

See [docs/FUTURE_PHASE_2.md](docs/FUTURE_PHASE_2.md) and [docs/ROADMAP.md](docs/ROADMAP.md).

---

## Optional integrations

The architecture can support tools that operate over the Markdown corpus without becoming canonical dependencies.

Examples include:

- Obsidian for browsing and graph visualization
- Graphify for rebuildable graph output under `derived/graphify/`
- Marp for presentations generated from selected Markdown notes
- Dataview for optional frontmatter-driven local views

---

## Documentation

- [Quickstart](docs/QUICKSTART.md)
- [MCP and SQLite FTS5](docs/MCP.md)
- [User guide](docs/USER_GUIDE.md)
- [CLI specification](docs/CLI_SPEC.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Extraction & OCR](docs/EXTRACTION.md)
- [Note schema](docs/NOTE_SCHEMA.md)
- [Folder structure](docs/FOLDER_STRUCTURE.md)
- [Privacy](docs/PRIVACY.md)
- [Security](SECURITY.md)
- [Contributing](CONTRIBUTING.md)
- [Roadmap](docs/ROADMAP.md)
- [v0.2.0 release notes](docs/RELEASE_NOTES_v0.2.0.md)

---

## Development

Run the test suite:

```bash
pytest -q
```

The v0.2.0 release was validated with 90 passing tests. For v0.3.0, the release integration reported **96 passing Windows tests**, a clean wheel installation, and passing GitHub Actions test/package jobs on Ubuntu with Python 3.11 and 3.12. This public repository is reusable independently of any personal KevBrain vault.

---

## License

MIT. See [LICENSE](LICENSE).
