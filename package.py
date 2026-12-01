#!/usr/bin/env python
"""
Build a clean, redistributable zip of the project.

  python package.py

Produces dist/spotify-to-navidrome.zip containing everything needed to run,
with no runtime state, downloaded music, caches, or local binaries.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
OUT = DIST / "spotify-to-navidrome.zip"

INCLUDE = [
    "fetch.py",
    "bootstrap.py",
    "package.py",
    "run.ps1",
    "run.sh",
    "requirements.txt",
    "README.md",
    "LICENSE",
    "CONTRIBUTING.md",
    ".gitignore",
    "csv/sample-playlist.csv",
    "csv/.gitkeep",
    "music/.gitkeep",
    "state/.gitkeep",
    "bin/.gitkeep",
]

SKIP_DIRS = {"dist", "__pycache__", "state", "music", "bin", ".git", ".venv", "venv"}


def main() -> None:
    DIST.mkdir(exist_ok=True)
    written: list[str] = []
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in INCLUDE:
            src = ROOT / rel
            if not src.exists():
                print(f"  skip (missing): {rel}")
                continue
            arcname = f"spotify-to-navidrome/{rel}"
            if rel.endswith(".sh"):
                info = zipfile.ZipInfo(arcname)
                info.external_attr = 0o755 << 16  # keep it executable on unix
                info.compress_type = zipfile.ZIP_DEFLATED
                info.date_time = (2026, 1, 1, 0, 0, 0)
                z.writestr(info, src.read_bytes())
            else:
                z.write(src, arcname)
            written.append(rel)
    size_kb = OUT.stat().st_size / 1024
    print(f"\nbuilt {OUT}  ({size_kb:.1f} KB, {len(written)} files)")
    for rel in written:
        print(f"  + {rel}")


if __name__ == "__main__":
    main()
