#!/usr/bin/env python
"""
One-command bootstrap: makes the project runnable on any machine.

  python bootstrap.py

It will:
  1. verify Python >= 3.9
  2. pip-install the three Python deps if missing
  3. locate FFmpeg on PATH, or download a static build into ./bin

Cross-platform: Windows, Linux, macOS. Re-running is cheap and idempotent.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BIN = ROOT / "bin"
REQS = ROOT / "requirements.txt"


def log(msg: str) -> None:
    print(f"[bootstrap] {msg}")


def check_python() -> None:
    if sys.version_info < (3, 9):
        sys.exit(f"[bootstrap] Python 3.9+ required, found {sys.version.split()[0]}")
    log(f"python {sys.version.split()[0]} ok")


def ensure_deps() -> None:
    missing = []
    for mod in ("yt_dlp", "mutagen", "rapidfuzz"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if not missing:
        log("python deps present")
        return
    log(f"installing deps: {', '.join(missing)}")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(REQS)])


def ffmpeg_present() -> bool:
    if shutil.which("ffmpeg"):
        return True
    return (BIN / "ffmpeg.exe").exists() or (BIN / "ffmpeg").exists()


def _download(url: str, dest: Path) -> None:
    log(f"downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as r, dest.open("wb") as f:
        shutil.copyfileobj(r, f)


def ensure_ffmpeg() -> None:
    if ffmpeg_present():
        log("ffmpeg found")
        return

    BIN.mkdir(exist_ok=True)
    system = platform.system().lower()
    machine = platform.machine().lower()

    if system == "windows":
        url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
        archive = BIN / "ffmpeg.zip"
        _download(url, archive)
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                name = Path(member).name
                if name in ("ffmpeg.exe", "ffprobe.exe"):
                    with z.open(member) as src, (BIN / name).open("wb") as dst:
                        shutil.copyfileobj(src, dst)
        archive.unlink(missing_ok=True)
        log("ffmpeg installed into ./bin")
    elif system == "linux":
        # BtbN publishes separate builds for x86-64 and arm64.
        # Raspberry Pi and many cloud VMs are arm64; using the wrong binary
        # silently fails at runtime.
        if machine in ("aarch64", "arm64"):
            build = "linuxarm64"
        else:
            build = "linux64"
        url = f"https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-{build}-gpl.tar.xz"
        archive = BIN / "ffmpeg.tar.xz"
        _download(url, archive)
        with tarfile.open(archive) as t:
            for member in t.getmembers():
                name = Path(member.name).name
                if name in ("ffmpeg", "ffprobe") and member.isfile():
                    src = t.extractfile(member)
                    dst = BIN / name
                    with src, dst.open("wb") as out:  # type: ignore[union-attr]
                        shutil.copyfileobj(src, out)  # type: ignore[arg-type]
                    dst.chmod(0o755)
        archive.unlink(missing_ok=True)
        log(f"ffmpeg ({build}) installed into ./bin")
    elif system == "darwin":
        if shutil.which("brew"):
            log("installing ffmpeg via Homebrew")
            subprocess.check_call(["brew", "install", "ffmpeg"])
        else:
            sys.exit(
                "[bootstrap] macOS: install Homebrew then run `brew install ffmpeg`, "
                "or download a static build into ./bin"
            )
    else:
        sys.exit(f"[bootstrap] unsupported platform {system}; install ffmpeg manually")


def main() -> None:
    check_python()
    ensure_deps()
    ensure_ffmpeg()
    log("ready. try:  python fetch.py scan  &&  python fetch.py download --dry-run")


if __name__ == "__main__":
    main()
