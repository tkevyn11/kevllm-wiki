# Release v0.3.1

Status: **[published](https://github.com/tkevyn11/kevllm-wiki/releases/tag/v0.3.1)**. The v0.3.0 release and its checksum remain unchanged.

## Changes

- Local stdio MCP accepts explicit `--vault` and `--index` arguments; these override environment paths and solve clients that omit environment configuration.
- `llm-wiki doctor --vault PATH --index PATH` reports resolved paths and index document count, without printing note bodies. Keep its local path output private.
- Missing index responses distinguish unconfigured paths, missing files and unreadable indexes. Doctor and normal MCP handle corrupt or incompatible-schema indexes without returning note content, modifying note or database content, or leaking local paths in tool results.
- The first-run documentation uses a disposable fictional note, canonical `wiki/` indexing and a checksum-verified release wheel. Version 0.3.0 users retain the environment-only setup.
- Package and MCP server version: 0.3.1. Agent skill 1.1.0 is separate from the software release.

No automatic writes to the knowledge vault; no hosted search service. The released software retains Windows/Linux Python 3.11/3.12 support. Windows CI does not substitute for desktop Codex/Cursor verification.

## Release verification

The published wheel was independently downloaded and its SHA-256 matched the tested artifact: `93f2b550b9bea0b72a3371e2139bb644cd5b8db40efe9cbd76550181ff04a0a0`. Windows/Linux CI passed with 102 tests. Native Windows Cursor Desktop retrieval passed with an unchanged fictional note hash. Codex Desktop was not verified. See [first run](FIRST_RUN_v0.3.1.md).

When the Cursor project server is connected but its tools are missing from an agent chat, reload the enabled project server, fully restart Cursor, reopen the disposable project, and start a fresh local agent chat. This resolved the observed Windows desktop namespace issue without touching global settings.
