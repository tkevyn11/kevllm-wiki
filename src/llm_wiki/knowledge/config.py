"""Load indexer and server settings from TOML, with an optional local overlay."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

# Shipped with the package. A deployment may replace this object before load_settings runs.
DEFAULT_CONFIG = Path(__file__).resolve().with_name("default.toml")

_INT_KEYS = (
    "max_file_bytes",
    "max_query_chars",
    "max_terms",
    "max_search_limit",
    "default_search_limit",
    "max_topic_limit",
    "default_topic_limit",
    "max_note_chars",
    "default_note_chars",
    "excerpt_chars",
    "max_response_bytes",
    "query_timeout_ms",
    "section_chunk_chars",
    "short_cjk_row_cap",
)


@dataclass(frozen=True)
class Settings:
    vault: Path | None
    index_path: Path | None
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    max_file_bytes: int
    max_query_chars: int
    max_terms: int
    max_search_limit: int
    default_search_limit: int
    max_topic_limit: int
    default_topic_limit: int
    max_note_chars: int
    default_note_chars: int
    excerpt_chars: int
    max_response_bytes: int
    query_timeout_ms: int
    section_chunk_chars: int
    short_cjk_row_cap: int
    authoritative_statuses: tuple[str, ...]
    config_digest: str


def _read_toml(path: Path) -> dict:
    with path.open("rb") as handle:
        loaded = tomllib.load(handle)
    if not isinstance(loaded, dict):
        raise TypeError(f"config must be a table: {path}")
    return loaded


def _as_str_tuple(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{key} must be a list of strings")
    return tuple(value)


def _digest(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _env_path(*names: str) -> Path | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return Path(value)
    return None


def load_settings(
    *,
    vault: Path | None = None,
    index_path: Path | None = None,
    config_path: Path | None = None,
    apply_env_paths: bool = True,
) -> Settings:
    path = config_path or _env_path("LLM_WIKI_CONFIG", "KEVBRAIN_CONFIG") or DEFAULT_CONFIG
    data = _read_toml(path)
    overlay = path.with_name("overrides.local.toml")
    if overlay.is_file() and config_path is None:
        local = _read_toml(overlay)
        data.update(local)

    include = _as_str_tuple(data.get("include", []), "include")
    exclude = _as_str_tuple(data.get("exclude", []), "exclude")
    ints: dict[str, int] = {}
    for key in _INT_KEYS:
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{key} must be an integer")
        ints[key] = value
    statuses = _as_str_tuple(data.get("authoritative_statuses", []), "authoritative_statuses")

    if apply_env_paths and vault is None:
        vault = _env_path("LLM_WIKI_VAULT", "KEVBRAIN_VAULT")
    if apply_env_paths and index_path is None:
        index_path = _env_path("LLM_WIKI_INDEX", "KEVBRAIN_INDEX")

    digest_payload = {
        "include": include,
        "exclude": exclude,
        "authoritative_statuses": statuses,
        **ints,
    }
    return Settings(
        vault=vault,
        index_path=index_path,
        include=include,
        exclude=exclude,
        authoritative_statuses=statuses,
        config_digest=_digest(digest_payload),
        **ints,
    )
