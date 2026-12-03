"""Parse vault markdown into metadata, sections, and wikilinks."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_FENCE = re.compile(r"^(`{3,}|~{3,})")
_WIKILINK = re.compile(r"(!?)\[\[([^\]|#]+?)(#[^\]|]+)?(\|[^\]]+)?\]\]")

_FRONTMATTER_KEYS = (
    "id",
    "title",
    "type",
    "created",
    "updated",
    "status",
    "tags",
    "sources",
    "aliases",
    "related",
    "migration_batch",
    "confidence",
    "supersedes",
    "superseded_by",
    "evidence_type",
    "authors",
    "date_published",
    "original_slug",
    "llm_wiki_plain_text",
    "kevbrain_plain_text",
)


@dataclass
class Section:
    heading_path: str
    anchor: str
    line_start: int
    line_end: int
    text: str


@dataclass
class RawLink:
    target: str
    heading: str | None
    alias: str | None
    kind: str


@dataclass
class ResolvedLink:
    target: str
    heading: str | None
    alias: str | None
    kind: str
    status: str
    resolved_path: str | None
    candidates: list[str] = field(default_factory=list)


@dataclass
class ParsedNote:
    rel: str
    note_id: str
    title: str
    note_type: str | None
    status: str | None
    tags: list[str]
    aliases: list[str]
    sources: list
    frontmatter: dict
    migration_batch: str | None
    body: str
    normalized_text: str
    sections: list[Section]
    links: list[RawLink]
    resolved_links: list[ResolvedLink]
    domain: str
    subdomain: str
    size: int
    mtime_ns: int
    sha256: str
    opt_out: bool = False


class FrontmatterError(ValueError):
    pass


def _yaml_mapping(raw: str) -> dict:
    def load(value: str) -> dict:
        loaded = yaml.safe_load(value)
        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise FrontmatterError("frontmatter is not a mapping")
        return loaded

    try:
        return load(raw)
    except yaml.YAMLError:
        cleaned = "".join(char for char in raw if char in "\n\t" or unicodedata.category(char) != "Cc")
        try:
            return load(cleaned)
        except yaml.YAMLError as exc:
            raise FrontmatterError("frontmatter is not valid YAML") from exc


def normalize_text(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text = raw.decode("utf-8")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", text)


def search_text(text: str) -> str:
    """NFKC for fullwidth matching. Case folding is left to the FTS tokenizer."""
    return unicodedata.normalize("NFKC", text)


def folded_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def quality_reason(raw: bytes, text: str | None, max_bytes: int) -> str | None:
    if len(raw) > max_bytes:
        return "too_large"
    if b"\x00" in raw:
        return "binary_contaminated"
    if text is None:
        return None
    controls = sum(1 for char in text if unicodedata.category(char) == "Cc" and char not in "\n\t")
    if text and controls / len(text) >= 0.01:
        return "binary_contaminated"
    return None


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item)]
    return [str(value)]


def _json_key(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise FrontmatterError("frontmatter key is not JSON-compatible")


def _jsonable(value: object) -> object:
    """Convert a YAML value to JSON without stringifying mappings or dates.

    `str()` on a dict or date fabricates Python repr text (`{'a': 1}`,
    `datetime.date(...)`). Dates become ISO strings. Unknown objects are
    rejected instead of being turned into invented metadata.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {_json_key(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    raise FrontmatterError("frontmatter value is not JSON-compatible")


def _sources(value: object) -> list:
    """Keep source strings, mappings, and lists as JSON-compatible values."""
    if value is None:
        return []
    converted = _jsonable(value)
    if isinstance(converted, list):
        return [item for item in converted if item is not None and item != ""]
    if converted is None or converted == "":
        return []
    return [converted]


def _scalar(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _domain(rel: str) -> tuple[str, str]:
    """Folder domain between the allowlisted top-level directory and the filename.

    A note that sits directly in `10-sources`, `20-knowledge`, `30-maps`,
    `40-projects`, or `50-agent-memory` has two path segments, so both domain
    and subdomain are empty strings. That is the current convention, not a
    missing field. Nested notes use the in-between directories, for example
    `20-knowledge/neurosurgery/vascular/sah.md` -> domain `neurosurgery/vascular`.
    """
    parts = rel.split("/")
    if len(parts) <= 2:
        return "", ""
    domain = "/".join(parts[1:-1])
    return domain, parts[-2]


def obsidian_anchor(title: str) -> str:
    anchor = title.strip().casefold()
    anchor = re.sub(r"[^\w\s-]", "", anchor, flags=re.UNICODE)
    anchor = re.sub(r"\s+", "-", anchor.strip())
    return anchor


def _chunk_texts(text: str, limit: int) -> list[str]:
    """Split section text on paragraph boundaries, then by character length."""
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    buffer: list[str] = []
    size = 0
    for paragraph in text.split("\n\n"):
        extra = len(paragraph) + (2 if buffer else 0)
        if buffer and size + extra > limit:
            pieces.append("\n\n".join(buffer))
            buffer = [paragraph]
            size = len(paragraph)
        else:
            buffer.append(paragraph)
            size += extra
    if buffer:
        pieces.append("\n\n".join(buffer))
    output: list[str] = []
    for piece in pieces:
        if len(piece) <= limit:
            output.append(piece)
        else:
            output.extend(piece[index : index + limit] for index in range(0, len(piece), limit))
    return [piece for piece in output if piece]


def _chunks_for_lines(
    lines: list[str], first_line: int, limit: int
) -> list[tuple[str, int, int]]:
    """Map each chunk to the source lines that actually contain its text.

    Leading and trailing blank lines are not part of the chunk. Internal blank
    lines that fall between chunks are not attributed to either neighbor.
    """
    lo = 0
    hi = len(lines)
    while lo < hi and lines[lo].strip() == "":
        lo += 1
    while hi > lo and lines[hi - 1].strip() == "":
        hi -= 1
    if lo >= hi:
        return []
    selected = lines[lo:hi]
    base = first_line + lo
    text = "\n".join(selected)
    mapped: list[tuple[str, int, int]] = []
    cursor = 0
    for piece in _chunk_texts(text, limit):
        index = text.find(piece, cursor)
        if index < 0:
            index = cursor
        start_line = base + text.count("\n", 0, index)
        end_line = start_line + piece.count("\n")
        mapped.append((piece, start_line, end_line))
        cursor = index + len(piece)
    return mapped


def split_sections(body: str, chunk_chars: int, *, line_offset: int = 0) -> list[Section]:
    """Split body into sections.

    `line_offset` is the number of source-file lines that precede `body`
    (YAML frontmatter). Reported line numbers are 1-based positions in the
    original file, including that offset.
    """
    lines = body.split("\n")
    in_fence = False
    fence_char = ""
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    current: list[str] = []
    start = 1

    def flush(_end_line: int) -> None:
        nonlocal current, start
        heading = " > ".join(title for _, title in stack)
        anchor = obsidian_anchor(stack[-1][1]) if stack else ""
        # Content lines follow the heading line. Each chunk cites only the
        # lines that contain its own text. The first chunk also includes the
        # heading line, and does not extend through later chunks.
        first_content = start + 1 if stack else start
        chunks = _chunks_for_lines(current, first_content, chunk_chars)
        if not chunks:
            if heading:
                sections.append(
                    Section(
                        heading_path=heading,
                        anchor=anchor,
                        line_start=start + line_offset,
                        line_end=start + line_offset,
                        text="",
                    )
                )
            current = []
            return
        for index, (piece, piece_start, piece_end) in enumerate(chunks):
            if not piece and not heading:
                continue
            abs_start = start if index == 0 and stack else piece_start
            abs_end = max(piece_end, abs_start)
            sections.append(
                Section(
                    heading_path=heading,
                    anchor=anchor,
                    line_start=abs_start + line_offset,
                    line_end=abs_end + line_offset,
                    text=piece,
                )
            )
        current = []

    for number, line in enumerate(lines, start=1):
        fence = _FENCE.match(line)
        if fence:
            marker = fence.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            flush(number - 1)
            level = len(heading.group(1))
            title = heading.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            start = number
            continue
        current.append(line)
    flush(len(lines))
    return sections


def extract_links(text: str) -> list[RawLink]:
    links: list[RawLink] = []
    in_fence = False
    fence_char = ""
    for line in text.split("\n"):
        fence = _FENCE.match(line.lstrip())
        if fence:
            marker = fence.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
                continue
            if marker == fence_char:
                in_fence = False
                continue
        if in_fence:
            continue
        for match in _WIKILINK.finditer(line):
            target = match.group(2).strip().replace("\\", "/")
            if not target:
                continue
            heading = match.group(3)[1:].strip() if match.group(3) else None
            alias = match.group(4)[1:].strip() if match.group(4) else None
            kind = "embed" if match.group(1) else "wikilink"
            links.append(RawLink(target=target, heading=heading, alias=alias, kind=kind))
    return links


def frontmatter_line_offset(text: str, match: re.Match[str] | None) -> int:
    """Count source lines occupied by the opening YAML frontmatter block."""
    if match is None:
        return 0
    return text[: match.end()].count("\n")


def parse_note(rel: str, text: str, *, size: int, mtime_ns: int, chunk_chars: int) -> ParsedNote:
    frontmatter: dict = {}
    body = text
    match = _FRONTMATTER.match(text)
    line_offset = frontmatter_line_offset(text, match)
    if match:
        frontmatter = _yaml_mapping(match.group(1))
        body = text[match.end() :]

    title = _scalar(frontmatter.get("title"))
    if not title:
        h1 = re.search(r"(?m)^#\s+(.+)$", body)
        title = h1.group(1).strip() if h1 else Path(rel).stem
    note_id = _scalar(frontmatter.get("id")) or Path(rel).stem
    domain, subdomain = _domain(rel)
    sources = _sources(frontmatter.get("sources")) if "sources" in frontmatter else []
    kept: dict = {}
    for key in _FRONTMATTER_KEYS:
        if key not in frontmatter:
            continue
        if key == "sources":
            kept[key] = sources
        elif key in {"tags", "aliases"}:
            kept[key] = _string_list(frontmatter.get(key))
        else:
            kept[key] = _jsonable(frontmatter.get(key))
    opt_out = (
        frontmatter.get("llm_wiki_index") is False or frontmatter.get("kevbrain_index") is False
    )
    plain_text = (
        frontmatter.get("llm_wiki_plain_text") is True
        or frontmatter.get("kevbrain_plain_text") is True
    )
    if plain_text:
        body_line_count = body.count("\n") + (1 if body else 0)
        sections = [
            Section(
                heading_path="",
                anchor="",
                line_start=1 + line_offset,
                line_end=body_line_count + line_offset,
                text=body,
            )
        ]
    else:
        sections = split_sections(body, chunk_chars, line_offset=line_offset)
    return ParsedNote(
        rel=rel,
        note_id=note_id,
        title=title,
        note_type=_scalar(frontmatter.get("type")),
        status=_scalar(frontmatter.get("status")),
        tags=_string_list(frontmatter.get("tags")),
        aliases=_string_list(frontmatter.get("aliases")),
        sources=sources,
        frontmatter=kept,
        migration_batch=_scalar(frontmatter.get("migration_batch")),
        body=body,
        normalized_text=text,
        sections=sections,
        links=[] if plain_text else extract_links(body),
        resolved_links=[],
        domain=domain,
        subdomain=subdomain,
        size=size,
        mtime_ns=mtime_ns,
        sha256=content_sha256(text),
        opt_out=opt_out,
    )


def resolve_links(notes: list[ParsedNote]) -> None:
    by_path = {note.rel: note for note in notes}
    by_stem = {note.rel.removesuffix(".md"): note for note in notes}
    by_base: dict[str, list[ParsedNote]] = {}
    by_alias: dict[str, list[str]] = {}
    for note in notes:
        by_base.setdefault(Path(note.rel).stem, []).append(note)
        for alias in note.aliases:
            by_alias.setdefault(alias, []).append(note.rel)

    def exact(target: str) -> str | None:
        candidates = [target]
        if not target.endswith(".md"):
            candidates.append(f"{target}.md")
        for candidate in candidates:
            if candidate in by_path:
                return candidate
            if candidate in by_stem:
                return by_stem[candidate].rel
        return None

    for note in notes:
        resolved: list[ResolvedLink] = []
        for link in note.links:
            target = link.target
            status = "unresolved"
            resolved_path = exact(target)
            candidates: list[str] = []
            if resolved_path:
                status = "resolved"
            elif "/" in target:
                suffix = target if target.endswith(".md") else f"{target}.md"
                matches = [path for path in by_path if path == suffix or path.endswith("/" + suffix)]
                if len(matches) == 1:
                    resolved_path = matches[0]
                    status = "resolved"
                elif len(matches) > 1:
                    status = "ambiguous"
                    candidates = sorted(matches)
            else:
                base_matches = by_base.get(Path(target).stem, [])
                if len(base_matches) == 1:
                    resolved_path = base_matches[0].rel
                    status = "resolved"
                elif len(base_matches) > 1:
                    status = "ambiguous"
                    candidates = sorted(item.rel for item in base_matches)
                else:
                    alias_matches = by_alias.get(target, [])
                    if len(alias_matches) == 1:
                        resolved_path = alias_matches[0]
                        status = "resolved"
                    elif len(alias_matches) > 1:
                        status = "ambiguous"
                        candidates = sorted(alias_matches)
            resolved.append(
                ResolvedLink(
                    target=target,
                    heading=link.heading,
                    alias=link.alias,
                    kind=link.kind,
                    status=status,
                    resolved_path=resolved_path,
                    candidates=candidates,
                )
            )
        note.resolved_links = resolved
