# Marketplace listing preview

Local only. This file is not part of the portable skill and must not be uploaded until a separate approval.

Buyer-facing fields below contain no web addresses.

## Name check

Preferred name: `KevLLM Wiki — Local AI Knowledge Base`

- 37 characters, measured in Python. The published limit is 60.
- It is not a filename or a hyphenated slug.
- The project and the package stay `kevllm-wiki` and `llm-wiki`. This name is only the marketplace title.
- Fallback if a validator rejects the dash: `KevLLM Wiki Local Knowledge Base`.
- Another listing, "LLM Wiki Builder — AI-Powered Markdown Knowledge Base", had no uses when checked. The similar-name rule applies to a proven listing (a sale or 10 or more users). This name was not submitted for a live duplicate check.

## Listing

- Product: KevLLM Wiki — Local AI Knowledge Base
- Tagline: Your knowledge. Your machine. Your AI agents.
- Price: Free
- Skill version: 1.0.0
- Core software version: 0.3.0
- Primary category: Agents & Orchestration (`agents-orchestration`)
- Secondary categories: Technical Documentation (`technical-documentation`), Productivity (`productivity`)
- Agensi tools: none

Summary:

Your knowledge. Your machine. Your AI agents. KevLLM Wiki keeps a Markdown library on your computer and lets your agent search it without changing the notes.

Description (498 characters, the text live on Agensi):

Your knowledge. Your machine. Your AI agents.

KevLLM Wiki is an open-source, local-first knowledge system that turns your documents into a searchable Markdown library. It connects your knowledge to AI agents through a read-only MCP server powered by SQLite FTS5.

Keep control of your files without relying on proprietary knowledge hosting. Verified with Cursor on Windows using Python 3.12.

Your library stays local, but hosted AI models may receive retrieved text through your chosen AI client.

What it does:

- Keeps your notes on your computer as ordinary Markdown files
- Turns documents into notes and waits for you to approve them
- Lets your agent search those notes without editing them
- Checks that the library and its search file are healthy

Who it's for:

- People with a folder of Markdown notes — search that folder from an agent without sending the files to a hosted index
- People starting a new private library — create the library, add a document, and review the note before it is kept

Requirements:

- Python 3.11 or 3.12
- Windows or Linux

Requirement note: Cursor was tested on Windows with Python 3.12. Codex is documented only. macOS and Python 3.13 or newer were not verified. Optional OCR is not part of this skill.

Permissions:

- Terminal, file read, file write, network, and environment variables
- Hosts used only for the pinned install: github.com, pypi.org, files.pythonhosted.org
- Files: the library directory the user names, a database outside that directory, and an MCP config file only if the user asks
- Environment variables are local paths, not API keys. Note text is not uploaded by this skill.

Limitations:

A Cursor desktop session on Windows with Python 3.12 called all four read-only tools. The server reported software 0.3.0, a healthy index, zero stale files, and the synthetic note. Thirteen inspected file hashes stayed unchanged. The Codex setup is documented and was not given that desktop test. macOS and Python 3.13 or newer were not verified. Ubuntu CI covered Python 3.11 and 3.12 for the software tests. The search index does not refresh itself. There is no PyPI package for 0.3.0. A hosted chat model can still receive a note if the user's own MCP client sends tool results to it.

Support: Public project issues. Do not attach private notes, vault excerpts, or credentials.

Keywords: kevllm wiki, local knowledge base, markdown notes, obsidian, read-only search
