"""UTF-8 byte-aware response shaping for MCP tool payloads."""

from __future__ import annotations

import json
from typing import Any


def utf8_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def slice_utf8(text: str, *, offset: int, max_bytes: int) -> tuple[str, bool, int]:
    """Return a character slice starting at `offset` that fits in `max_bytes` UTF-8 bytes."""
    if offset < 0:
        offset = 0
    if offset >= len(text):
        return "", False, offset
    chunk = text[offset:]
    encoded = chunk.encode("utf-8")
    if len(encoded) <= max_bytes:
        return chunk, False, offset + len(chunk)
    # Walk back to a valid character boundary inside the byte budget.
    clipped = encoded[:max_bytes]
    while clipped:
        try:
            decoded = clipped.decode("utf-8")
            break
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    else:
        decoded = ""
    next_offset = offset + len(decoded)
    return decoded, next_offset < len(text), next_offset


def payload_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def fit_payload(payload: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Shrink a tool response until it fits max_bytes, marking truncation explicitly."""
    if payload_bytes(payload) <= max_bytes:
        return payload

    # Prefer trimming list-shaped fields first.
    for key in ("results", "skipped", "outlinks", "attachments", "sections", "candidates"):
        value = payload.get(key)
        if not isinstance(value, list):
            continue
        while value and payload_bytes(payload) > max_bytes:
            value.pop()
            payload["truncated"] = True
            payload["truncation_reason"] = f"response exceeded {max_bytes} UTF-8 bytes"

    # Drop bulky metadata before cutting note text, so a later page cursor can
    # follow the content that was actually returned.
    frontmatter = payload.get("frontmatter")
    if isinstance(frontmatter, dict) and payload_bytes(payload) > max_bytes:
        payload["frontmatter"] = {}
        payload["frontmatter_truncated"] = True
        payload["truncated"] = True
        payload["truncation_reason"] = f"response exceeded {max_bytes} UTF-8 bytes"

    # Shrink large string fields.
    for key in ("content", "excerpt"):
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        while value and payload_bytes(payload) > max_bytes:
            keep = max(0, int(len(value) * 0.8))
            value = value[:keep]
            payload[key] = value
            payload["truncated"] = True
            payload["truncation_reason"] = f"response exceeded {max_bytes} UTF-8 bytes"
            if keep == 0:
                break

    topics = payload.get("topics")
    if isinstance(topics, dict) and payload_bytes(payload) > max_bytes:
        for group in list(topics.keys()):
            entries = topics.get(group)
            if not isinstance(entries, list):
                continue
            while entries and payload_bytes(payload) > max_bytes:
                entries.pop()
                payload["truncated"] = True
                payload["truncation_reason"] = f"response exceeded {max_bytes} UTF-8 bytes"

    domains = payload.get("domains")
    if isinstance(domains, dict) and payload_bytes(payload) > max_bytes:
        # Keep counts but drop keys until the payload fits.
        for key in list(domains.keys())[20:]:
            domains.pop(key, None)
        payload["domains_truncated"] = True
        payload["truncated"] = True

    if payload_bytes(payload) > max_bytes:
        # Last resort: return a compact error-shaped payload.
        return {
            "error": "response_too_large",
            "message": f"response exceeded {max_bytes} UTF-8 bytes after truncation",
            "truncated": True,
        }
    return payload
