# Install KevLLM Wiki 0.3.0

Ask before downloading or installing.

## Requirements

- Python 3.11 or 3.12. The package metadata allows `>=3.11`. Only 3.11 and 3.12 were tested.
- Windows or Linux. macOS was not tested.
- The standard-library `sqlite3` module must include FTS5 with the Porter unicode61 tokenizer and the trigram tokenizer. Official CPython builds include both. `llm-wiki mcp` exits 2 when either tokenizer is missing.

Check the interpreter before installing:

```bash
python -c "import sys; print(sys.version)"
```

Stop if the version is older than 3.11. Tell the user that 3.13 and newer are unverified rather than claiming they work.

## Pinned wheel

The software version is 0.3.0. Install this wheel, not a PyPI name:

```bash
python -m pip install "https://github.com/tkevyn11/kevllm-wiki/releases/download/v0.3.0/llm_wiki-0.3.0-py3-none-any.whl"
```

SHA-256 of `llm_wiki-0.3.0-py3-none-any.whl`:

```text
ba244c12ca75a8335b9f51768c1e2fe486592f22f4a7d00000e6e4c9cd448024
```

Download the file, hash it, and compare before `pip install` of the local file when the user wants an offline check. `pip install llm-wiki` is not this release. There is no PyPI publication for 0.3.0.

A checkout install remains valid for people building from the public Git tag `v0.3.0`:

```bash
python -m pip install .
```

Do not use `pip install -e ".[ocr]"` unless the user explicitly asks for optional local OCR. That extra is outside this skill.

## After install

```bash
llm-wiki --help
```

The help text includes `init`, `ingest`, `list`, `search`, `open`, `summarize`, `link`, `check`, `query`, `lint`, `review`, `index`, `mcp`, and `replica`.

The published download URL is the intended release asset. Do not tell the user it has been fetched successfully unless that download was just performed and the hash matched.
