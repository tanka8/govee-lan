"""Fail if a tracked file contains something that identifies a real network or account.

This repo is public. Fixtures use made-up addresses (10.0.0.x) and device ids that start
with 00:11:22:33. Run: python tools/hygiene.py
"""

from __future__ import annotations

import re
import subprocess
import sys

PATTERNS = {
    "home-network address": re.compile(r"\b192\.168\.(?!0\.0/16)\d{1,3}\.\d{1,3}\b"),  # the RFC 1918 range itself is fine
    "Govee device id": re.compile(r"(?<![0-9A-Fa-f]:)\b(?!00:11:22:33)(?:[0-9A-Fa-f]{2}:){7}[0-9A-Fa-f]{2}\b"),
    "MAC address": re.compile(r"(?<![0-9A-Fa-f]:)\b(?!00:11:22)(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b(?!:[0-9A-Fa-f])"),
    "UUID-shaped key": re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
    "email address": re.compile(r"\b[\w.+-]+@(?!users\.noreply\.github\.com|example\.)[\w-]+\.[\w.]+\b"),
}
SKIP = ("tools/hygiene.py", "LICENSE")


def main() -> int:
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                           capture_output=True, text=True, check=True).stdout.split()
    bad = 0
    for path in files:
        if path in SKIP or path.endswith((".png", ".jpg", ".ico")):
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for what, rx in PATTERNS.items():
                if rx.search(line):
                    print(f"{path}:{n}: {what}: {line.strip()[:120]}")
                    bad += 1
    if bad:
        print(f"{bad} line(s) look like private data; use made-up values.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
