#!/usr/bin/env python
"""
spotify-to-navidrome

Reads Exportify playlist CSVs, dedupes tracks, resolves each to a downloadable
source via yt-dlp, converts to Opus, tags it with the CSV metadata plus
cover art, and lays the result out as an Artist/Album/Track tree that
Navidrome indexes without configuration.

Subcommands
-----------
  scan       Import every CSV under ./csv into the SQLite state store.
  download   Resolve + fetch every pending track (resumable).
  status     Print progress and a per-status breakdown.
  retry      Flip failed tracks back to pending, then run download.

Examples
--------
  python fetch.py scan
  python fetch.py download --dry-run
  python fetch.py download --workers 3
  python fetch.py download --limit 20
  python fetch.py retry
  python fetch.py status
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as futures
import csv
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    import yt_dlp
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus
    from rapidfuzz import fuzz
except ImportError as _exc:  # missing deps on a fresh machine
    sys.exit(
        f"missing dependency ({_exc.name}). Run `python bootstrap.py` "
        "or `pip install -r requirements.txt` first."
    )

ROOT = Path(__file__).resolve().parent
CSV_DIR = ROOT / "csv"
MUSIC_DIR = ROOT / "music"
STATE_DIR = ROOT / "state"
TMP_DIR = STATE_DIR / "tmp"
DB_PATH = STATE_DIR / "library.db"
BIN_DIR = ROOT / "bin"


def ffmpeg_location() -> Optional[str]:
    """Return a directory or binary yt-dlp can use, or None if already on PATH."""
    if shutil.which("ffmpeg"):
        return None
    for name in ("ffmpeg.exe", "ffmpeg"):
        if (BIN_DIR / name).exists():
            return str(BIN_DIR)
    return None


DB_LOCK = threading.Lock()

# Exportify column names; they drift between exports, so accept variants.
COL_TITLE = "Track Name"
COL_ARTISTS = "Artist Name(s)"
COL_ALBUM = "Album Name"
COL_ALBUM_ARTIST = "Album Artist Name(s)"
COL_ISRC = "ISRC"
DURATION_COLS = ("Track Duration (ms)", "Duration (ms)")
RELEASE_COLS = ("Album Release Date", "Release Date")
TRACK_NUM_COLS = ("Track Number",)
DISC_NUM_COLS = ("Disc Number",)
IMAGE_COLS = ("Album Image URL",)


def pick(row: dict, *names: str) -> str:
    for n in names:
        v = row.get(n)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


# --------------------------------------------------------------------------- #
# state store
# --------------------------------------------------------------------------- #


def db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tracks (
            id           TEXT PRIMARY KEY,
            title        TEXT NOT NULL,
            artists      TEXT NOT NULL,
            album        TEXT,
            album_artist TEXT,
            isrc         TEXT,
            duration_ms  INTEGER,
            year         TEXT,
            track_num    INTEGER,
            disc_num     INTEGER,
            playlists    TEXT,
            image_url    TEXT,
            status       TEXT NOT NULL DEFAULT 'pending',
            path         TEXT,
            source_url   TEXT,
            error        TEXT,
            attempts     INTEGER NOT NULL DEFAULT 0,
            updated_at   TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_status ON tracks(status);
        """
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def norm(s: Optional[str]) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def track_key(isrc: str, artists: str, title: str) -> str:
    if isrc and isrc.strip():
        return "isrc:" + isrc.strip().upper()
    digest = hashlib.sha1(f"{norm(artists)}|{norm(title)}".encode()).hexdigest()[:20]
    return "nm:" + digest


_WIN_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_name(name: str, maxlen: int = 150) -> str:
    name = _WIN_BAD.sub("", name or "").strip()
    name = name.rstrip(" .")
    if not name:
        name = "_"
    stem = name.split(".")[0].upper()
    if stem in _WIN_RESERVED:
        name = "_" + name
    return name[:maxlen].rstrip(" .") or "_"


def year_from(release: Optional[str]) -> str:
    if not release:
        return ""
    m = re.search(r"(\d{4})", release)
    return m.group(1) if m else ""


def parse_duration_ms(raw: Optional[str]) -> int:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return 0


def parse_int(raw: Optional[str], default: int = 0) -> int:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# scan: CSV -> DB
# --------------------------------------------------------------------------- #


def scan(conn: sqlite3.Connection) -> None:
    csvs = sorted(CSV_DIR.glob("*.csv"))
    if not csvs:
        print(f"[scan] no CSVs in {CSV_DIR} -- drop your Exportify exports there.")
        return

    inserted = updated = 0
    for path in csvs:
        playlist = path.stem
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if COL_TITLE not in (reader.fieldnames or []):
                print(f"[scan] skip {path.name}: not an Exportify CSV")
                continue
            for row in reader:
                title = (row.get(COL_TITLE) or "").strip()
                artists = (row.get(COL_ARTISTS) or "").strip()
                if not title:
                    continue
                isrc = (row.get(COL_ISRC) or "").strip()
                key = track_key(isrc, artists, title)
                existing = conn.execute(
                    "SELECT playlists, status FROM tracks WHERE id=?", (key,)
                ).fetchone()
                if existing:
                    pls = set(filter(None, (existing["playlists"] or "").split("\x1f")))
                    if playlist not in pls:
                        pls.add(playlist)
                        conn.execute(
                            "UPDATE tracks SET playlists=? WHERE id=?",
                            ("\x1f".join(sorted(pls)), key),
                        )
                        updated += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO tracks
                      (id, title, artists, album, album_artist, isrc, duration_ms,
                       year, track_num, disc_num, playlists, image_url, status, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'pending', ?)
                    """,
                    (
                        key,
                        title,
                        artists,
                        pick(row, COL_ALBUM),
                        pick(row, COL_ALBUM_ARTIST) or artists,
                        isrc,
                        parse_duration_ms(pick(row, *DURATION_COLS)),
                        year_from(pick(row, *RELEASE_COLS)),
                        parse_int(pick(row, *TRACK_NUM_COLS)),
                        parse_int(pick(row, *DISC_NUM_COLS), 1),
                        playlist,
                        pick(row, *IMAGE_COLS),
                        time.strftime("%Y-%m-%dT%H:%M:%S"),
                    ),
                )
                inserted += 1
        conn.commit()
        print(f"[scan] {path.name}: playlist '{playlist}'")

    total = conn.execute("SELECT COUNT(*) c FROM tracks").fetchone()["c"]
    print(f"[scan] done. new={inserted} playlist-links={updated} total_unique={total}")


# --------------------------------------------------------------------------- #
# search + match
# --------------------------------------------------------------------------- #


def build_query(row: sqlite3.Row) -> str:
    artists = row["artists"].split(";")[0].strip() if row["artists"] else ""
    return f"{row['title']} {artists}".strip()


_PENALTY_WORDS = ("cover", "remix", "sped up", "nightcore", "8d", "live", "karaoke")

# Minimum score to accept a candidate.  The weighted sum of title (×0.55) and
# artist (×0.30) tops out at 85 before bonuses, so 60 requires a reasonable
# match on at least title without relying solely on duration/channel bonuses.
_SCORE_THRESHOLD = 60


def score_candidate(entry: dict, row: sqlite3.Row) -> float:
    """Rank a search hit against the Spotify track: title, artist, duration."""
    etitle = entry.get("title") or ""
    eartist = (entry.get("uploader") or entry.get("channel") or "").replace(
        " - Topic", ""
    )
    edur = entry.get("duration") or 0

    title_score = fuzz.token_set_ratio(norm(row["title"]), norm(etitle))
    artist_score = max(
        (
            fuzz.partial_ratio(norm(a), norm(eartist))
            for a in row["artists"].split(";")
            if a.strip()
        ),
        default=0,
    )
    score = 0.55 * title_score + 0.30 * artist_score

    target = (row["duration_ms"] or 0) / 1000.0
    if target > 0 and edur > 0:
        diff = abs(edur - target)
        if diff <= 4:
            score += 15
        elif diff <= 8:
            score += 8
        elif diff <= 15:
            score += 2
        elif diff > 45:
            score -= 20

    # Prefer official/topic uploads; penalise alternate versions.
    blob = f"{etitle} {eartist}".lower()
    if "topic" in blob or "official" in blob:
        score += 5
    if any(w in blob for w in _PENALTY_WORDS):
        score -= 10
    return score


def search_and_pick(row: sqlite3.Row, ydl_opts: dict) -> Optional[dict]:
    query = build_query(row)
    opts = dict(ydl_opts)
    opts.update(
        {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "noplaylist": True,
        }
    )
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch8:{query}", download=False)
    except Exception as exc:  # network/parse errors
        raise RuntimeError(f"search failed: {exc}") from exc

    entries = [e for e in (info.get("entries") or []) if e]
    if not entries:
        return None
    # Score once per entry and keep the value to avoid calling score_candidate
    # twice for the best hit (once as sort key, once for threshold check).
    scored = sorted(
        ((score_candidate(e, row), e) for e in entries),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best = scored[0]
    if best_score < _SCORE_THRESHOLD:
        return None
    return best


# --------------------------------------------------------------------------- #
# artwork (iTunes Search API -- free, no key)
# --------------------------------------------------------------------------- #


def fetch_artwork(album_artist: str, album: str, hint_url: str = "") -> Optional[bytes]:
    # Prefer the Spotify album image Exportify already gives us.
    if hint_url:
        try:
            req = urllib.request.Request(
                hint_url, headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if data:
                return data
        except Exception:
            pass
    if not album:
        return None
    term = urllib.parse.quote_plus(f"{album_artist} {album}".strip())
    url = f"https://itunes.apple.com/search?term={term}&entity=album&limit=1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        results = data.get("results") or []
        if not results:
            return None
        art = results[0].get("artworkUrl100", "")
        if not art:
            return None
        art = art.replace("100x100bb", "600x600bb")
        req2 = urllib.request.Request(art, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req2, timeout=20) as resp:
            return resp.read()
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# tagging
# --------------------------------------------------------------------------- #


def tag_opus(path: Path, row: sqlite3.Row, art: Optional[bytes]) -> None:
    audio = OggOpus(str(path))
    audio["title"] = [row["title"]]
    audio["artist"] = [a.strip() for a in row["artists"].split(";") if a.strip()]
    if row["album"]:
        audio["album"] = [row["album"]]
    if row["album_artist"]:
        audio["albumartist"] = [row["album_artist"]]
    if row["year"]:
        audio["date"] = [row["year"]]
    if row["track_num"]:
        audio["tracknumber"] = [str(row["track_num"])]
    if row["disc_num"]:
        audio["discnumber"] = [str(row["disc_num"])]
    if row["isrc"]:
        audio["isrc"] = [row["isrc"]]
    audio["comment"] = [f"playlists: {row['playlists'].replace(chr(31), ', ')}"]
    if art:
        pic = Picture()
        pic.type = 3
        pic.mime = "image/jpeg"
        pic.desc = "Cover"
        pic.data = art
        audio["metadata_block_picture"] = [
            base64.b64encode(pic.write()).decode("ascii")
        ]
    audio.save()


def target_path(row: sqlite3.Row) -> Path:
    album_artist = safe_name(row["album_artist"] or row["artists"] or "Unknown Artist")
    album = safe_name(row["album"] or "Unknown Album")
    title = safe_name(row["title"])
    num = f"{row['track_num']:02d} - " if row["track_num"] else ""
    return MUSIC_DIR / album_artist / album / f"{num}{title}.opus"


# --------------------------------------------------------------------------- #
# download one track
# --------------------------------------------------------------------------- #


def download_one(row: sqlite3.Row, base_opts: dict) -> tuple[str, str]:
    """Returns (status, detail). status in {done, failed, skipped}."""
    dest = target_path(row)
    if dest.exists() and dest.stat().st_size > 0:
        return "done", str(dest)

    entry = search_and_pick(row, base_opts)
    if not entry:
        return "failed", "no confident match for query: " + build_query(row)

    url = entry.get("webpage_url") or entry.get("url")
    if not url:
        return "failed", "search hit had no url"

    dest.parent.mkdir(parents=True, exist_ok=True)

    # Each track gets its own scratch directory so concurrent workers downloading
    # the same YouTube video ID (e.g. a popular song matched by multiple queries)
    # never collide on the same temp file.
    track_tmp = TMP_DIR / row["id"].replace(":", "_")
    track_tmp.mkdir(parents=True, exist_ok=True)

    try:
        dl_opts = dict(base_opts)
        dl_opts.update(
            {
                "quiet": True,
                "no_warnings": True,
                "format": "bestaudio/best",
                "outtmpl": str(track_tmp / "%(id)s.%(ext)s"),
                "noplaylist": True,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "opus",
                        "preferredquality": "0",
                    },
                ],
                "retries": 5,
                "fragment_retries": 5,
                "socket_timeout": 30,
            }
        )
        with yt_dlp.YoutubeDL(dl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
        vid = info.get("id") or "audio"

        # Prefer the expected .opus output; fall back to the first .opus file
        # found (yt-dlp may suffix the original extension before .opus in some
        # versions), and only then to any file.  Handing a .webm to OggOpus
        # would raise immediately, so filter for .opus first.
        produced = track_tmp / f"{vid}.opus"
        if not produced.exists():
            opus_matches = sorted(track_tmp.glob(f"{vid}*.opus"))
            if opus_matches:
                produced = opus_matches[0]
            else:
                any_matches = sorted(track_tmp.glob(f"{vid}.*"))
                if not any_matches:
                    return "failed", "post-process produced no file"
                produced = any_matches[0]

        art = fetch_artwork(
            row["album_artist"] or row["artists"],
            row["album"] or "",
            row["image_url"] or "",
        )
        tag_opus(produced, row, art)
        shutil.move(str(produced), str(dest))
    finally:
        # Always clean up the per-track scratch dir, even if tagging raised.
        shutil.rmtree(track_tmp, ignore_errors=True)

    return "done", str(dest)


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_download(args: argparse.Namespace) -> None:
    conn = db()
    init_db(conn)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)

    rows = conn.execute(
        "SELECT * FROM tracks WHERE status='pending' ORDER BY artists, album, track_num, title"
    ).fetchall()
    if args.limit:
        rows = rows[: args.limit]
    if not rows:
        print(
            "[download] nothing pending. run 'scan' first, or 'retry' to requeue failures."
        )
        return

    base_opts = {"cachedir": str(STATE_DIR / "ytcache")}
    ff = ffmpeg_location()
    if ff:
        base_opts["ffmpeg_location"] = ff

    if args.dry_run:
        print(f"[download] DRY RUN -- {len(rows)} pending tracks would be fetched:\n")
        for r in rows:
            print(f"  {r['artists']} - {r['title']}   ->  {target_path(r)}")
            print(f"      query: {build_query(r)}")
        return

    done = failed = 0
    total = len(rows)
    lock = threading.Lock()

    def work(row: sqlite3.Row) -> None:
        nonlocal done, failed
        try:
            status, detail = download_one(row, base_opts)
        except Exception as exc:
            status, detail = "failed", f"{type(exc).__name__}: {exc}"
        with lock:
            with DB_LOCK:
                if status == "done":
                    conn.execute(
                        "UPDATE tracks SET status='done', path=?, error=NULL, attempts=attempts+1, updated_at=? WHERE id=?",
                        (detail, time.strftime("%Y-%m-%dT%H:%M:%S"), row["id"]),
                    )
                    done += 1
                else:
                    conn.execute(
                        "UPDATE tracks SET status='failed', error=?, attempts=attempts+1, updated_at=? WHERE id=?",
                        (detail, time.strftime("%Y-%m-%dT%H:%M:%S"), row["id"]),
                    )
                    failed += 1
                conn.commit()
            mark = "ok " if status == "done" else "FAIL"
            print(
                f"[{done + failed}/{total}] {mark} {row['artists']} - {row['title']}"
                + ("" if status == "done" else f"  ({detail})")
            )

    workers = max(1, args.workers)
    if workers == 1:
        for row in rows:
            work(row)
    else:
        with futures.ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(work, rows))

    print(
        f"\n[download] finished. done={done} failed={failed} "
        f"(failures remain 'failed'; run 'retry' to requeue)"
    )


def cmd_scan(args: argparse.Namespace) -> None:
    conn = db()
    init_db(conn)
    scan(conn)


def cmd_retry(args: argparse.Namespace) -> None:
    conn = db()
    init_db(conn)
    n = conn.execute("SELECT COUNT(*) c FROM tracks WHERE status='failed'").fetchone()[
        "c"
    ]
    if n == 0:
        print("[retry] no failed tracks.")
        return
    conn.execute("UPDATE tracks SET status='pending', error=NULL WHERE status='failed'")
    conn.commit()
    print(f"[retry] requeued {n} failed tracks.")
    cmd_download(args)


def cmd_status(args: argparse.Namespace) -> None:
    conn = db()
    init_db(conn)
    rows = conn.execute(
        "SELECT status, COUNT(*) c FROM tracks GROUP BY status"
    ).fetchall()
    counts = {r["status"]: r["c"] for r in rows}
    total = sum(counts.values())
    print(f"total unique tracks: {total}")
    for status in ("done", "pending", "failed", "skipped"):
        if counts.get(status):
            print(f"  {status:8s} {counts[status]}")
    failed = conn.execute(
        "SELECT artists, title, error FROM tracks WHERE status='failed' LIMIT 20"
    ).fetchall()
    if failed:
        print("\nrecent failures:")
        for f in failed:
            print(f"  {f['artists']} - {f['title']}  ::  {f['error']}")


def main() -> None:
    p = argparse.ArgumentParser(description="Exportify CSV -> Navidrome library.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("scan", help="import CSVs into the state store")
    sp.set_defaults(func=cmd_scan)

    dp = sub.add_parser("download", help="fetch pending tracks")
    dp.add_argument("--workers", type=int, default=3)
    dp.add_argument("--limit", type=int, default=0)
    dp.add_argument("--dry-run", action="store_true")
    dp.set_defaults(func=cmd_download)

    rp = sub.add_parser("retry", help="requeue failed tracks then download")
    rp.add_argument("--workers", type=int, default=3)
    rp.add_argument("--limit", type=int, default=0)
    rp.add_argument("--dry-run", action="store_true")
    rp.set_defaults(func=cmd_retry)

    stp = sub.add_parser("status", help="show progress")
    stp.set_defaults(func=cmd_status)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
