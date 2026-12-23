import typer
from . import commands

app = typer.Typer(help="Local-first markdown wiki CLI.")
review_app = typer.Typer(
    help="List, show, approve, or reject extracts waiting for review.",
    no_args_is_help=True,
)
app.add_typer(review_app, name="review")


@app.command()
def init(
    library: str | None = typer.Option(None, "--library", "-C", help="Library root path."),
    allow_framework_root: bool = typer.Option(
        False,
        "--allow-framework-root",
        help="Allow init inside this package source checkout.",
    ),
) -> None:
    """Initialize library folders and starter files."""
    commands.cmd_init(library=library, allow_framework_root=allow_framework_root)


@app.command("list")
def list_notes(
    library: str | None = typer.Option(None, "--library", "-C"),
    note_type: str | None = typer.Option(None, "--type"),
    tag: str | None = typer.Option(None, "--tag"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List notes from wiki."""
    commands.cmd_list(library=library, note_type=note_type, tag=tag, as_json=as_json)


@app.command()
def ingest(
    input: str = typer.Argument(..., help="Input file or directory."),
    library: str | None = typer.Option(None, "--library", "-C"),
    note_type: str = typer.Option("source", "--type"),
    title: str | None = typer.Option(None, "--title"),
    note_id: str | None = typer.Option(None, "--id"),
    summarize: bool = typer.Option(True, "--summarize/--no-summarize"),
    link_suggestions: bool = typer.Option(False, "--link-suggestions"),
    touch_related: bool = typer.Option(False, "--touch-related"),
    extract: bool = typer.Option(False, "--extract", help="Quality-gated path. Only clean extracts become notes."),
    ocr: bool = typer.Option(False, "--ocr", help="Local OCR for images and scanned PDFs. Requires --extract."),
) -> None:
    """Ingest local files into raw and create notes."""
    commands.cmd_ingest(
        input_path=input,
        library=library,
        note_type=note_type,
        title=title,
        note_id=note_id,
        summarize=summarize,
        link_suggestions=link_suggestions,
        touch_related=touch_related,
        extract=extract,
        ocr=ocr,
    )


@review_app.command("list")
def review_list(
    library: str | None = typer.Option(None, "--library", "-C"),
) -> None:
    """List extracts that are waiting for a decision."""
    commands.cmd_review_list(library=library)


@review_app.command("show")
def review_show(
    item: str = typer.Argument(..., help="Review id from `review list`."),
    library: str | None = typer.Option(None, "--library", "-C"),
) -> None:
    """Show one review item without changing it."""
    commands.cmd_review_show(item=item, library=library)


@review_app.command("approve")
def review_approve(
    item: str = typer.Argument(..., help="Review id to promote into wiki/."),
    library: str | None = typer.Option(None, "--library", "-C"),
) -> None:
    """Promote one reviewed extract into a canonical note."""
    commands.cmd_review_approve(item=item, library=library)


@review_app.command("reject")
def review_reject(
    item: str = typer.Argument(..., help="Review id to keep out of wiki/."),
    library: str | None = typer.Option(None, "--library", "-C"),
) -> None:
    """Record a rejection and leave wiki/ unchanged."""
    commands.cmd_review_reject(item=item, library=library)


@app.command()
def search(
    query: str = typer.Argument(...),
    library: str | None = typer.Option(None, "--library", "-C"),
    limit: int = typer.Option(10, "--limit"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Keyword search in notes."""
    commands.cmd_search(query=query, library=library, limit=limit, as_json=as_json)


@app.command()
def open(
    id_or_path: str = typer.Argument(...),
    library: str | None = typer.Option(None, "--library", "-C"),
) -> None:
    """Open a note by id or path."""
    commands.cmd_open(id_or_path=id_or_path, library=library)


@app.command()
def summarize(
    id_or_path: str = typer.Argument(...),
    library: str | None = typer.Option(None, "--library", "-C"),
    mode: str = typer.Option("local", "--mode"),
    write: bool = typer.Option(False, "--write", help="Write summary back into note."),
) -> None:
    """Summarize note content (local mode only)."""
    commands.cmd_summarize(id_or_path=id_or_path, library=library, mode=mode, write=write)


@app.command()
def link(
    from_id: str = typer.Argument(...),
    to_id: str = typer.Argument(...),
    library: str | None = typer.Option(None, "--library", "-C"),
    relation: str = typer.Option("related", "--relation"),
    bidirectional: bool = typer.Option(True, "--bidirectional/--no-bidirectional"),
) -> None:
    """Create relationship between notes via frontmatter."""
    commands.cmd_link(from_id=from_id, to_id=to_id, library=library, relation=relation, bidirectional=bidirectional)


@app.command()
def check(
    library: str | None = typer.Option(None, "--library", "-C"),
    strict: bool = typer.Option(False, "--strict"),
) -> None:
    """Validate schema and links."""
    commands.cmd_check(library=library, strict=strict)


@app.command()
def query(
    question: str = typer.Argument(..., help="Question to ask against wiki notes."),
    library: str | None = typer.Option(None, "--library", "-C"),
    top_k: int = typer.Option(5, "--top-k"),
    save: bool = typer.Option(False, "--save"),
) -> None:
    """Synthesize an answer from relevant wiki notes."""
    commands.cmd_query(question=question, library=library, top_k=top_k, save=save)


@app.command()
def lint(
    library: str | None = typer.Option(None, "--library", "-C"),
    strict: bool = typer.Option(False, "--strict"),
) -> None:
    """Run structural checks and wiki health warnings."""
    commands.cmd_lint(library=library, strict=strict)


@app.command("index")
def index_vault_cmd(
    vault: str = typer.Option(..., "--vault", help="Markdown or Obsidian vault root."),
    db: str = typer.Option(..., "--db", help="SQLite index path. Must not live inside the vault."),
    config: str | None = typer.Option(None, "--config", help="TOML include/exclude and limit file."),
    rebuild: bool = typer.Option(False, "--rebuild", help="Rebuild the index from scratch."),
    wait: float = typer.Option(0, "--wait", help="Seconds to wait for another writer to finish."),
) -> None:
    """Build or refresh the SQLite FTS5 index. Does not start MCP."""
    from llm_wiki.knowledge.cli import main_index

    argv = ["--vault", vault, "--db", db, "--wait", str(wait)]
    if config:
        argv.extend(["--config", config])
    if rebuild:
        argv.append("--rebuild")
    raise typer.Exit(main_index(argv))


@app.command("mcp")
def mcp_cmd(
    synthetic: bool = typer.Option(False, "--synthetic", help="Serve the built-in demo index."),
    vault: str | None = typer.Option(None, "--vault", help="Vault root for normal mode."),
    index: str | None = typer.Option(None, "--index", help="SQLite index path for normal mode."),
    replica_vault: str | None = typer.Option(None, "--replica-vault"),
    replica_index: str | None = typer.Option(None, "--replica-index"),
    replica_manifest: str | None = typer.Option(None, "--replica-manifest"),
    replica_config: str | None = typer.Option(None, "--replica-config"),
) -> None:
    """Serve the read-only knowledge MCP server on stdio."""
    from llm_wiki.knowledge.cli import main_mcp

    argv: list[str] = []
    if synthetic:
        argv.append("--synthetic")
    if vault:
        argv.extend(["--vault", vault])
    if index:
        argv.extend(["--index", index])
    if replica_vault:
        argv.extend(["--replica-vault", replica_vault])
    if replica_index:
        argv.extend(["--replica-index", replica_index])
    if replica_manifest:
        argv.extend(["--replica-manifest", replica_manifest])
    if replica_config:
        argv.extend(["--replica-config", replica_config])
    main_mcp(argv)


@app.command("doctor")
def doctor_cmd(
    vault: str | None = typer.Option(None, "--vault", help="Vault root to inspect."),
    index: str | None = typer.Option(None, "--index", help="SQLite index path to inspect."),
) -> None:
    """Report resolved vault/index paths and whether the index can be opened."""
    from llm_wiki.knowledge.cli import main_doctor

    argv: list[str] = []
    if vault:
        argv.extend(["--vault", vault])
    if index:
        argv.extend(["--index", index])
    raise typer.Exit(main_doctor(argv))


@app.command("replica")
def replica_cmd(
    export: str = typer.Option(..., "--export", help="Approved plain-text export directory."),
    manifest: str = typer.Option(..., "--manifest", help="Allowlist manifest JSON."),
    replica: str = typer.Option(..., "--replica", help="New replica vault directory."),
    db: str = typer.Option(..., "--db", help="New SQLite path outside the replica vault."),
    config: str | None = typer.Option(None, "--config"),
) -> None:
    """Build a verified restricted replica from an approved plain-text export."""
    from llm_wiki.knowledge.cli import main_replica_build

    argv = ["--export", export, "--manifest", manifest, "--replica", replica, "--db", db, "--rebuild"]
    if config:
        argv.extend(["--config", config])
    raise typer.Exit(main_replica_build(argv))


if __name__ == "__main__":
    app()
