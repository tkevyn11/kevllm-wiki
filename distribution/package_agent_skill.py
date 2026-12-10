"""Build a deterministic zip of distribution/agent-skill only.

Run from the repository root:

    python distribution/package_agent_skill.py

No network. No GitHub Actions workflow.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "distribution" / "agent-skill"
MARKET = ROOT / "distribution" / "marketplace"
OUT = ROOT / "dist" / "agent-skill"
FIXED_TIME = (2026, 12, 3, 0, 0, 0)
ALLOWED_URL = "https://github.com/tkevyn11/kevllm-wiki/releases/download/v0.3.0/llm_wiki-0.3.0-py3-none-any.whl"
WHEEL_SHA256 = "ba244c12ca75a8335b9f51768c1e2fe486592f22f4a7d00000e6e4c9cd448024"
EXPECTED = [
    "LICENSE.txt",
    "SKILL.md",
    "references/install.md",
    "references/library.md",
    "references/mcp.md",
    "references/privacy.md",
    "references/troubleshooting.md",
    "references/upgrade.md",
]
SECRET_PATTERNS = [
    r"BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY",
    r"AKIA[0-9A-Z]{16}",
    r"ghp_[A-Za-z0-9]{20,}",
    r"xox[baprs]-[A-Za-z0-9-]{10,}",
    r"sk-[A-Za-z0-9]{20,}",
    r"(?i)api[_-]?key\s*=\s*\S+",
    r"(?i)password\s*=\s*\S+",
    r"C:\\Users\\",
    r"/Users/kevyn",
    r"kevbrainllmwiki",
]


def read_normalized(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def fail(findings: list[str], message: str) -> None:
    findings.append(message)


def main() -> int:
    findings: list[str] = []
    present = sorted(
        path.relative_to(SKILL).as_posix()
        for path in SKILL.rglob("*")
        if path.is_file()
    )
    if present != EXPECTED:
        fail(findings, f"skill files {present} != {EXPECTED}")
    accepted = {".md", ".txt", ".json", ".yaml", ".yml"}
    for name in present:
        if Path(name).suffix.lower() not in accepted:
            fail(findings, f"extension not accepted by Agensi MCP: {name}")

    skill_text = []
    file_rows = []
    for name in EXPECTED:
        path = SKILL / name
        if not path.is_file():
            continue
        data = read_normalized(path)
        file_rows.append(
            {
                "path": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
        )
        skill_text.append(data.decode("utf-8"))
        for pattern in SECRET_PATTERNS:
            if re.search(pattern, data.decode("utf-8", errors="replace")):
                fail(findings, f"secret pattern in {name}: {pattern}")

    combined = "\n".join(skill_text)
    urls = sorted(set(re.findall(r"https?://[^\s)\"'`<>]+", combined)))
    if urls != [ALLOWED_URL]:
        fail(findings, f"unexpected URLs in skill: {urls}")
    if WHEEL_SHA256 not in combined:
        fail(findings, "wheel checksum missing from skill")
    if "agensi_tools" in combined.lower() or "openrouter." in combined:
        fail(findings, "paid tool reference in skill")

    frontmatter = combined.split("---", 2)
    # SKILL.md is the first file alphabetically? No. Parse SKILL.md directly.
    skill_md = (SKILL / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    parts = skill_md.split("---", 2)
    if len(parts) < 3 or parts[0].strip():
        fail(findings, "SKILL.md frontmatter missing")
    else:
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is None:
            fail(findings, "PyYAML is required to validate frontmatter")
        else:
            meta = yaml.safe_load(parts[1])
            name = str(meta.get("name", ""))
            if name != "KevLLM Wiki — Local AI Knowledge Base":
                fail(findings, f"unexpected skill name: {name}")
            if len(name) > 60:
                fail(findings, "name longer than 60 characters")
            if not meta.get("description") or not meta.get("version"):
                fail(findings, "description or version missing")
            if str(meta.get("version")) != "1.0.0":
                fail(findings, "skill version is not 1.0.0")

    listing_text = "\n".join(
        path.read_text(encoding="utf-8") for path in MARKET.rglob("*") if path.is_file()
    )
    if re.search(r"https?://", listing_text):
        fail(findings, "buyer-facing listing contains a URL")
    if "Local Markdown Knowledge Wiki" in listing_text:
        fail(findings, "listing renamed the product")

    OUT.mkdir(parents=True, exist_ok=True)
    zip_path = OUT / "kevllm-wiki-agent-skill-1.0.0.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name in EXPECTED:
            data = read_normalized(SKILL / name)
            info = zipfile.ZipInfo(name)
            info.date_time = FIXED_TIME
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    zip_bytes = zip_path.read_bytes()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()
    if len(zip_bytes) > 5 * 1024 * 1024 or len(EXPECTED) > 100:
        fail(findings, "package exceeds agent submission limits")

    manifest = {
        "skill_version": "1.0.0",
        "software_version": "0.3.0",
        "file_count": len(EXPECTED),
        "files": file_rows,
        "zip": zip_path.name,
        "zip_bytes": len(zip_bytes),
        "zip_sha256": zip_sha,
        "wheel_sha256": WHEEL_SHA256,
        "findings": findings,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (OUT / "SHA256SUMS.txt").write_text(
        f"{zip_sha}  {zip_path.name}\n",
        encoding="utf-8",
    )
    report = {
        "status": "pass" if not findings else "fail",
        "file_count": len(EXPECTED),
        "zip_bytes": len(zip_bytes),
        "zip_sha256": zip_sha,
        "paid_agensi_tools": [],
        "private_repository_material": False,
        "findings": findings,
    }
    (OUT / "security-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
