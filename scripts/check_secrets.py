"""Fail if anything that looks like a secret is about to be committed.

Scans every tracked file plus untracked files that git would not ignore.
Run before pushing:   python scripts/check_secrets.py
CI runs it on every push and pull request.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PATTERNS = {
    "Telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "GitHub token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{30,}\b"),
    "OpenAI/Anthropic style key": re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{32,}\b"),
    "Private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
}
# KEY=value lines that must stay empty in committed files.
SENSITIVE_ASSIGNMENT = re.compile(
    r"^\s*([A-Z0-9_]*(?:API_KEY|TOKEN|PASSWORD|SECRET|PRIVATE_KEY|CHAT_ID|ALLOWED_USERS|EMAIL))\s*=\s*(\S.*)$"
)
SKIP_SUFFIXES = {".ico", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".db", ".pyc", ".lock", ".rar", ".zip"}
SKIP_FILES = {"scripts/check_secrets.py", "tests/unit/test_secret_scan.py"}
# Obvious placeholders are fine in docs/examples.
PLACEHOLDER = re.compile(r"^(<.*>|your[-_ ].*|xxx+|\.\.\.|changeme|example.*|\$\{.*\})$", re.IGNORECASE)


def candidate_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    ).stdout
    return [f for f in out.splitlines() if f and f not in SKIP_FILES and Path(f).suffix.lower() not in SKIP_SUFFIXES]


def scan_text(name: str, text: str) -> list[str]:
    findings: list[str] = []
    env_like = name.endswith((".env", ".env.example", ".yml", ".yaml", ".toml", ".ini", ".bat", ".sh"))
    for number, line in enumerate(text.splitlines(), start=1):
        for label, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append(f"{name}:{number}: {label}")
        if env_like:
            match = SENSITIVE_ASSIGNMENT.match(line)
            if match:
                value = match.group(2).strip().strip("\"'")
                if value and not PLACEHOLDER.match(value) and not value.startswith("#"):
                    findings.append(f"{name}:{number}: {match.group(1)} has a value (must be empty)")
    return findings


def main() -> int:
    findings: list[str] = []
    for name in candidate_files():
        if Path(name).name == ".env" or name.endswith("/.env"):
            findings.append(f"{name}: .env file is tracked or not ignored")
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        findings.extend(scan_text(name, text))
    if findings:
        print("Possible secrets found - do NOT push:\n  " + "\n  ".join(findings))
        return 1
    print("check_secrets: no secrets found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
