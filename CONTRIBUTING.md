# Contributing

Small, focused project. Keep it that way.

## Dev setup

```bash
git clone <your-fork-url>
cd spotify-to-navidrome
python bootstrap.py            # deps + ffmpeg
python fetch.py scan
python fetch.py download --dry-run
```

## Ground rules

- One logical change per PR.
- `fetch.py` stays dependency-light: `yt-dlp`, `mutagen`, `rapidfuzz`. New heavy
  deps need a strong reason.
- Never commit `state/`, `music/`, `bin/`, or real `csv/` exports — `.gitignore`
  already covers them.
- Keep it cross-platform. Anything shell-specific needs both `run.ps1` and
  `run.sh` equivalents, or lives in Python.
- The matching heuristic is the heart of it. If you change scoring in
  `score_candidate`, include a before/after on a handful of tricky tracks
  (covers, live versions, remixes) in the PR description. The acceptance
  threshold lives in `_SCORE_THRESHOLD` (default 60); penalty words are in
  `_PENALTY_WORDS`. Both constants are at module level for easy tuning.

## Ideas that fit

- Additional download backends (Deezer/Qobuz lossless) behind the same DB.
- M3U8 output per playlist so players other than Navidrome get the grouping.
- A `--since` filter or playlist whitelist for partial refreshes.
- Better artwork fallback chain.

## Reporting bugs

Include: OS, `python --version`, the command run, the `error` string from
`python fetch.py status`, and (if a wrong match) the `source_url` from the DB.
