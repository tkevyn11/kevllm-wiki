"""Filesystem roots that must never back an unrestricted or replica MCP session.

The packaged default is empty. A private deployment can assign ``PROTECTED_ROOTS``
before a replica build, or set ``LLM_WIKI_PROTECTED_ROOTS`` to a path-separator
list. These are path prefixes, not secrets.
"""

from __future__ import annotations

import os
from pathlib import Path

PROTECTED_ROOTS: tuple[Path, ...] = ()


def configured_roots() -> tuple[Path, ...]:
    raw = os.environ.get("LLM_WIKI_PROTECTED_ROOTS", "")
    extra = tuple(Path(part) for part in raw.split(os.pathsep) if part)
    return PROTECTED_ROOTS + extra


def path_under_protected_root(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return True
    for root in configured_roots():
        try:
            candidate = root.resolve()
        except OSError:
            continue
        if _is_same_or_under(resolved, candidate):
            return True
    return False


def _is_same_or_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return path == root
