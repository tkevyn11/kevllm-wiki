# Release candidate v0.3.1

Status: **not published**. The v0.3.0 release and its checksum remain unchanged.

## Changes

- Local stdio MCP accepts explicit `--vault` and `--index` arguments; these override environment paths and solve clients that omit environment configuration.
- `llm-wiki doctor --vault PATH --index PATH` reports resolved paths and index document count, without printing note bodies. Keep its local path output private.
- Missing index responses distinguish unconfigured paths, missing files and unreadable indexes. Doctor and normal MCP handle corrupt or incompatible-schema indexes without returning note content, modifying note or database content, or leaking local paths in tool results.
- The first-run documentation uses a disposable fictional note, canonical `wiki/` indexing and a checksum-verified release wheel. Version 0.3.0 users retain the environment-only setup.
- Package and MCP server version: 0.3.1. Agent skill candidate: 1.1.0, to be submitted only after software publication and separate review.

No automatic writes to the knowledge vault; no hosted search service. The released software retains Windows/Linux Python 3.11/3.12 support. Windows CI does not substitute for desktop Codex/Cursor verification.

## Candidate verification

Build in an isolated checkout of this candidate commit, test the resulting wheel, and verify its SHA-256 before installation. Do not publish a release, tag, install link or marketplace update until the artifact, CI and independent review are complete. See `distribution/v0.3.1-release-prep/GITHUB_RELEASE.md` for the verified artifact record.
