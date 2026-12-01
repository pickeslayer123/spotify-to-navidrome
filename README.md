# spotify-to-navidrome

Turns Exportify playlist exports into a Navidrome-ready music library. One command,
fully automated, resumable, cross-platform, no manual downloading.

```
Exportify CSV  ->  dedupe (ISRC)  ->  YouTube search + match  ->  Opus + tags + art  ->  music/<Artist>/<Album>/<NN - Title>.opus
```

## Quick start (any OS)

```bash
# 1. bootstrap: installs Python deps and fetches a static FFmpeg into ./bin
./run.sh setup          # Linux/macOS
.\run.ps1 setup         # Windows PowerShell

# 2. drop your Exportify CSVs into csv/   (delete the sample one first)

# 3. go
./run.sh scan
./run.sh download --dry-run     # preview every query + destination
./run.sh download --workers 3   # the real run
./run.sh status
./run.sh retry                  # requeue any low-confidence misses
```

No global installs required beyond Python 3.9+. `bootstrap.py` handles `pip`
packages and downloads FFmpeg itself, so it runs on a machine that has only Python.

## What's inside

| File | Purpose |
|---|---|
| `fetch.py` | the pipeline: `scan` / `download` / `retry` / `status` |
| `bootstrap.py` | one-shot setup: deps + FFmpeg (Win/Linux download, macOS via brew) |
| `run.sh` / `run.ps1` | launchers that find a working Python 3 |
| `package.py` | builds the redistributable `dist/*.zip` |
| `csv/` | drop Exportify exports here |
| `music/` | the library Navidrome serves |
| `state/library.db` | SQLite ledger: every track, status, path, playlists |

Works on Windows, Linux, and macOS. Paths are all relative to the script, so the
folder is fully portable — unzip anywhere and run it.

## How it works

`scan` imports every CSV, dedupes by ISRC (a song in five playlists downloads
once), and stores it in SQLite. `download` searches `ytsearch8:"<title> <artist>"`,
scores candidates on title similarity, artist similarity, and duration delta, and
only fetches confident matches. Each track is converted to Opus, tagged with
`title/artist/album/albumartist/date/tracknumber/discnumber/isrc`, and given
embedded cover art (Spotify's image from the CSV, iTunes API fallback). Output is
laid out as `artist/album/NN - title.opus` so Navidrome needs zero configuration.

Matches scoring under threshold are not downloaded — they go to `failed` so you can
review them instead of polluting the library. The scorer penalises cover versions,
remixes, live recordings, nightcore/sped-up/8D audio, and karaoke uploads.

## Quality

yt-dlp pulls best-available audio (typically ~128–160 kbps Opus). Great for casual
listening and a Pi/Navidrome setup, not lossless. The deduped catalogue lives in
`state/library.db`, so a lossless upgrade later is a re-run against a different
`download_one()` backend, not a re-scrape.

## Scaling to 4000+

- `--workers 3` is a safe default; drop to 1–2 if you see HTTP 429 rate limiting.
- Idempotent: finished files are skipped on the next run.
- Close the terminal mid-run and relaunch — it resumes.

## Share / redistribute

Build a clean zip (no music, no state, no local binaries):

```bash
python package.py     # -> dist/spotify-to-navidrome.zip
```

The zip recipient just extracts, runs `run.ps1 setup` (or `./run.sh setup`), and
uses it. Nothing else needed.

## Publish as an open-source repo

The folder is already git-ready (`.gitignore`, `LICENSE`, `CONTRIBUTING.md`).

```bash
git init -b main
git add -A
git commit -m "initial commit: exportify -> navidrome pipeline"
# create the remote and push (needs GitHub CLI authed, or make the repo in the UI):
gh repo create spotify-to-navidrome --public --source=. --push
#   without gh:  git remote add origin <url> && git push -u origin main
```

MIT licensed — anyone can use, fork, and redistribute.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `missing dependency` | run `python bootstrap.py` first |
| `no confident match` | obscure/region-locked track; `retry` later or add a row manually |
| `429` / rate limit | lower `--workers`, wait, rerun |
| No FFmpeg on PATH | `bootstrap.py` puts it in `./bin`; fetch.py finds it automatically |
| Wrong binary on Raspberry Pi / ARM server | `bootstrap.py` auto-detects arm64 and downloads the matching Linux build |
| Wrong song downloaded | inspect `source_url` in the DB; live/remix/cover/karaoke versions are penalised automatically |
