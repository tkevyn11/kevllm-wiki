# First run: v0.3.0 synthetic retrieval (Windows + Cursor)

This walkthrough installs the released software and indexes one fictional note in a disposable local library. It does not need your real notes, existing MCP configuration or any paid marketplace tools. Cursor desktop on Windows with Python 3.12 was previously tested for the release; the documented Codex setup was not desktop-tested. Ubuntu CI covered Python 3.11/3.12; macOS and Python 3.13+ were not verified. The exact example below was independently smoke-tested with the checksum-verified v0.3.0 wheel on Linux/Python 3.12.16, including installation, indexing and local stdio MCP retrieval. This is not a new Windows/Cursor desktop test.

If you found KevLLM Wiki through Agensi, connecting and signing in to the Agensi MCP loads the skill instructions. The local Python software and local stdio MCP server still need setup. A browser-only agent without access to your machine cannot do the local steps.

## 1. Install the exact released wheel

Open PowerShell in a Windows desktop with Python 3.12 installed (Python 3.11 is also supported; substitute `-3.11` below). Create a fresh temporary folder; the commands deliberately stop if that folder already exists. No existing libraries are modified.

```powershell
$root = Join-Path $env:TEMP "kevllm-wiki-first-run"
if (Test-Path $root) { throw "Choose a new unused folder before continuing." }
New-Item -ItemType Directory $root | Out-Null
Set-Location $root
py -3.12 -m venv .venv
$python = Join-Path $root ".venv\Scripts\python.exe"
$cli = Join-Path $root ".venv\Scripts\llm-wiki.exe"
& $python --version
$wheel = Join-Path $root "llm_wiki-0.3.0-py3-none-any.whl"
Invoke-WebRequest -Uri "https://github.com/tkevyn11/kevllm-wiki/releases/download/v0.3.0/llm_wiki-0.3.0-py3-none-any.whl" -OutFile $wheel
$expected = "ba244c12ca75a8335b9f51768c1e2fe486592f22f4a7d00000e6e4c9cd448024"
if ((Get-FileHash $wheel -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw "Wheel checksum mismatch. Do not install." }
& $python -m pip install $wheel
if ($LASTEXITCODE -ne 0) { throw "Installation failed. Stop here." }
& $cli --help
```

The checksum is published in the [v0.3.0 release notes](https://github.com/tkevyn11/kevllm-wiki/releases/tag/v0.3.0). The package is not on PyPI, although pip obtains dependencies from there. If the download or checksum fails, stop. Alternatively, install the exact `v0.3.0` Git tag using [Quickstart](QUICKSTART.md#1-install-the-framework). Do not assume that the newer development candidate 0.3.1 has the same command surface. Its explicit MCP path flags and doctor are not supported by the released 0.3.0 wheel.

## 2. Create the fictional library

Save the public [sample-paper.md](examples/sample-paper.md) as `sample-paper.md` in `$root`, outside the library. Alternatively paste the following exact content into a new Markdown file.

```markdown
# Distributed systems notes (fictional example)

This is entirely fictional example material for testing retrieval, not a research paper or clinical record.

Distributed systems coordinate independent computers over a network. In this invented example, three servers replicate a small configuration file. Each replica records the same version identifier; a client reads only after two replicas acknowledge that version. If one server becomes unavailable, the other two can still acknowledge a version. This example illustrates quorum-based coordination, and is not a claim about the design of a particular production system.
```

```powershell
$sample = Join-Path $root "sample-paper.md"
if (-not (Test-Path $sample)) { throw "Save the fictional sample-paper.md first." }
$library = Join-Path $root "library"
New-Item -ItemType Directory $library | Out-Null
Set-Location $library
& $cli init
& $cli ingest $sample
& $cli list
& $cli search "distributed systems"
& $cli open sample-paper
```

Ingest once. The `open` command may launch your default file viewer; if your environment has no viewer, open the canonical Markdown directly in an editor or run `Get-Content (Join-Path $library 'wiki\sample-paper.md')`. The CLI should show the sample and create `library/wiki/sample-paper.md`; `library/raw/sample-paper.md` preserves the original fictional source.

## 3. Build the local index

Still in the library root:

```powershell
& $cli index --vault wiki --db ../wiki.sqlite --rebuild
if ($LASTEXITCODE -ne 0) { throw "Index build failed. Stop here." }
$vault = Join-Path $library "wiki"
$db = Join-Path $root "wiki.sqlite"
```

Do not index the library root: both raw and canonical copies might be scanned and produce duplicate IDs. Keep the database outside the indexed vault. The server does not automatically refresh the index after notes change.

## 4. Connect Cursor to the local server

Display a ready-to-use JSON configuration with actual absolute paths:

```powershell
@{ mcpServers = @{ "kevllm-wiki-demo" = @{ type="stdio"; command=$cli; args=@("mcp"); env=@{ LLM_WIKI_VAULT=$vault; LLM_WIKI_INDEX=$db } } } } | ConvertTo-Json -Depth 8
```

In Cursor, add the generated server entry to the existing local MCP configuration (for example, the user-level `.cursor/mcp.json` or a disposable project configuration). Merge only this demo entry under `mcpServers`; do not replace existing servers. The generated JSON escapes Windows paths correctly. The tagged release uses the environment variables above, not the newer main-branch `--vault` / `--index` flags. Reload Cursor or restart the server if required; confirm that the client discovers the four read-only tools: `search_knowledge`, `get_note`, `search_by_topic`, and `get_knowledge_status`.

## 5. Verify the result

Ask the agent:

> Check the local knowledge index status. Search my local knowledge for distributed systems, then retrieve the matching original canonical Markdown note using the local MCP tool. Show me its source path and explain the fictional example using only that note.

Success requires that the tool reports a healthy index with no stale files, finds the sample by topic (the generated `index.md` may also match), and retrieves the canonical note `sample-paper.md` from the demo vault (not merely an answer from the model's general knowledge). Check the returned note against the local file `library/wiki/sample-paper.md`; it should describe three fictional servers and two acknowledgements. The preserved input is in `library/raw/sample-paper.md`. Do not substitute the server's in-memory `--synthetic` mode: that can test client discovery, but does not demonstrate retrieval from the indexed local note.

If the tools aren't present, check the generated executable path and the two environment variables. If the index is stale, rebuild it in step 3. On the tagged wheel, if the client cannot pass the environment variables, stop and report the client/configuration issue rather than using main-branch-only options.

Note the first blocker (installation, indexing, client tools, search, or original note retrieval) and whether assistance was required. To clean up, remove only the demo server entry you added, stop that server, and delete the disposable folder when you no longer need it.

## Privacy

Only use this fictional material for the first test. The server runs locally and is read-only, but a hosted model may receive retrieved note text through your client. Do not connect your real vault, secrets, or patient records to the demo. See [Privacy](PRIVACY.md) and [MCP setup](MCP.md).
