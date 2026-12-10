# Upgrade

Ask before replacing the installed package.

The library directory and the SQLite file stay where the user put them. An upgrade does not delete notes. Do not point a new install at a different library unless the user asks.

1. Confirm the current version with `llm-wiki --help` and the installed distribution version `0.3.0`.
2. Install the next pinned wheel the user names, into the same virtual environment. Do not run `pip install -U llm-wiki`.
3. Verify the new wheel's published SHA-256 before installing when a checksum is provided.
4. Run `llm-wiki --help` and `llm-wiki check` in the existing library.
5. Refresh the existing index:

```bash
llm-wiki index --vault /path/to/library --db /path/to/wiki.sqlite
```

Keep `--db` outside the vault. Use `--rebuild` only when the user wants a full rebuild or the status stays stale after an incremental refresh.

6. Call `get_knowledge_status`. Continue when `stale_files` is 0.

If the new command exits non-zero, leave the library in place and report the exit code. Do not restore by copying files from an unknown backup path.

This skill's first release pins software 0.3.0. There is no newer public release to install until one is published.
