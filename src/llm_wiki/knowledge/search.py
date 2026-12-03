"""Build FTS5 queries from caller text. Callers never supply raw MATCH syntax."""

from __future__ import annotations

import unicodedata

from llm_wiki.knowledge.config import Settings

_MODES = frozenset({"all", "any", "phrase"})


class QueryError(ValueError):
    pass


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def normalize_query(query: str, settings: Settings) -> str:
    if not isinstance(query, str):
        raise QueryError("query must be a string")
    text = unicodedata.normalize("NFKC", query).strip()
    if not text:
        raise QueryError("query is empty")
    if len(text) > settings.max_query_chars:
        raise QueryError("query is too long")
    return text


def match_expression(query: str, mode: str, settings: Settings) -> str:
    text = normalize_query(query, settings)
    if mode not in _MODES:
        raise QueryError("match must be all, any, or phrase")
    if mode == "phrase":
        return _quote(text)
    terms = text.split()
    if len(terms) > settings.max_terms:
        raise QueryError("too many terms")
    joiner = " AND " if mode == "all" else " OR "
    return joiner.join(_quote(term) for term in terms)


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def clamp(value: int, default: int, upper: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise QueryError("limit must be an integer")
    if value < 1:
        return 1
    return min(value, upper)


def like_contains(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def like_prefix(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "/%"
