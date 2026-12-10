---
name: "KevLLM Wiki — Local AI Knowledge Base"
description: "Use when the user asks to install, configure, or operate KevLLM Wiki 0.3.0: a local Markdown knowledge library with quality-gated ingest and a read-only SQLite search server for Codex or Cursor. Ask before installing, writing config, ingesting files, or using the network."
version: "1.0.0"
---

# KevLLM Wiki — Local AI Knowledge Base

KevLLM Wiki is a local-first command-line framework. Markdown files stay the source of truth. A SQLite FTS5 file is a rebuildable search cache. A local stdio server lets Codex or Cursor search that cache without editing notes.

The Python package name is `llm-wiki`. The product name remains KevLLM Wiki. This skill does not replace the software and does not copy its source.

## Ask before acting

Stop and get a clear yes before any of these:

1. Creating or installing into a virtual environment, downloading the wheel, or contacting the network.
2. Creating a library directory or writing an MCP client config file.
3. Ingesting, approving, rejecting, linking, or summarizing a file.
4. Building or rebuilding the SQLite index.

Use only a library path and a database path the user names. Never choose a personal vault, a home directory, or a path from another project. Never upload note text, index files, or environment values. Retrieved text stays in the local conversation unless the user already understands that a hosted chat model receives tool results from their own MCP client.

Do not install OCR models. Do not call any paid external tool. Do not run `pip install llm-wiki` or an unpinned upgrade.

## What has been verified

The 0.3.0 software tests passed on Windows with Python 3.12 and, in the public project CI, on Ubuntu with Python 3.11 and 3.12. Documented client configuration exists for Codex and Cursor. This skill does not claim macOS, Python 3.13 or newer, or an end-to-end test inside every agent product.

## Procedure

Follow the references in order. Repeat the approval check at each step that writes files or uses the network.

1. Check the interpreter and operating system in [references/install.md](references/install.md).
2. After approval, install the pinned 0.3.0 wheel and verify its SHA-256.
3. Create a new library in a directory the user chooses. See [references/library.md](references/library.md).
4. Ingest and review only files the user points at. Use synthetic examples until the user supplies their own.
5. Build the index outside the library. See [references/mcp.md](references/mcp.md).
6. Configure Codex or Cursor only when the user asks, using the documented snippets in that reference.
7. Call the four read-only tools and `get_knowledge_status` to confirm the index is fresh.
8. Use [references/troubleshooting.md](references/troubleshooting.md) when a command exits non-zero.
9. Upgrade only with [references/upgrade.md](references/upgrade.md).

Read [references/privacy.md](references/privacy.md) before indexing a real library.

## Commands this skill may run

`llm-wiki` commands: `init`, `ingest`, `list`, `search`, `open`, `summarize`, `link`, `check`, `query`, `lint`, `review`, `index`, and `mcp`.

`replica` is a separate restricted-export workflow. Do not run it unless the user explicitly asks and provides an allowlist manifest they have already approved.

## License

The skill text and the software are MIT. Copyright (c) 2026 tkevyn11. The full notice is [LICENSE](LICENSE).
