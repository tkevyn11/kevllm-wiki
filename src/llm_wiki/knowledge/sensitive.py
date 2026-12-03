"""Supplementary secret and identifier checks.

These patterns are a safety net. They are not a complete guarantee that a note
contains no patient-identifiable or secret material. The allowlist is the
primary control, together with the rule that such material never enters the vault.
"""

from __future__ import annotations

import re

# Rule name only. The matched text is never returned or stored.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")),
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("github_token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("password_assignment", re.compile(r"(?i)\bpassword\s*=\s*\S+")),
    ("api_key_assignment", re.compile(r"(?i)\bapi[_-]?key\s*[:=]\s*\S+")),
    ("sg_nric", re.compile(r"\b[STFGM]\d{7}[A-Z]\b")),
    ("my_mykad", re.compile(r"\b\d{6}-\d{2}-\d{4}\b")),
    ("mrn_assignment", re.compile(r"(?i)\bMRN\s*[:#]\s*\d+")),
)


def matching_rules(text: str) -> list[str]:
    return [name for name, pattern in _RULES if pattern.search(text)]
