# socialMediaContentRunner

Local, free tooling for video creators. It reads clips on a Mac and writes searchable metadata (transcripts, frame notes, summaries, tags) so a stronger LLM can help pick footage for reels and long videos. Nothing is uploaded.

The first tool lives in [`video-indexer/`](video-indexer/).

Agent / research work should follow the loop conventions in **[my-ai](https://github.com/lammylol/my-ai)** (state tracking, iteration limits, verification, output format, stop rules). See [AGENTS.md](AGENTS.md) for the links.

---

## Video indexer

Scans a clips folder, skips clips already in a SQLite log, transcribes with `mlx_whisper`, grabs frames with ffmpeg, describes them with a local Ollama vision model, and appends to `video_index.md` / `video_index.jsonl`. A launchd job can run a batch every night.

### Setup (one time, Apple Silicon Mac)

```bash
cd video-indexer
bash setup.sh
```

Installs ffmpeg / Ollama if needed, pulls `gemma3:4b`, ensures `mlx-whisper`, and creates `~/Documents/SocialMedia/video-index/`. Safe to re-run. Python path is saved in that folder's `python_path.txt`.

### Run it manually

Use the Python from setup if it printed a venv path (or `$(cat ~/Documents/SocialMedia/video-index/python_path.txt)`).

```bash
# Smoke: list what would run
python3 video-indexer/index_videos.py "/path/to/clips" --dry-run

# Test on 5 clips
python3 video-indexer/index_videos.py "/path/to/clips" --limit 5

# Full manual batch (no cap — or pass --limit 50 yourself)
python3 video-indexer/index_videos.py "/path/to/clips"
```

Trigger the installed nightly job right now:

```bash
launchctl kickstart -k gui/$(id -u)/org.local.videoindexer
```

Useful flags: `--skip-vision`, `--allow-battery`, `--vision-model qwen2.5vl:7b`, `--force`, `--status`.

### Auto-run every night

One command (drive must be plugged in so the path resolves):

```bash
bash video-indexer/install_nightly.sh "/path/to/clips"
```

Optional: `--limit 50` (default), `--hour 2` (2:00 AM). Idempotent — re-running updates and reloads the job.

```bash
bash video-indexer/uninstall_nightly.sh
```

### External SSD

Clips often live under `system-mounted external drives`. In Terminal, drag the clips folder from Finder onto the window to paste the path.

- The drive must be **plugged in** when the job runs. If it isn't mounted, the indexer logs a clear skip and exits 0 (no error, no partial state) so that night is simply skipped.
- If macOS blocks reads, grant **Terminal** (and/or Python) **Full Disk Access** and/or **Removable Volumes** under System Settings → Privacy & Security.

### Big backlog

The nightly job processes **batches of 50** new clips per run (change with `install_nightly.sh ... --limit N`). Progress is resume-safe via `processed.sqlite` — each night picks up where the last left off. Check the end-of-run summary in the log (`processed_this_run`, `remaining`, `elapsed`) or:

```bash
python3 video-indexer/index_videos.py --status
```

### Mac awake

Keep the Mac **plugged in**, lid open (or use Amphetamine / similar to stay awake). Missed calendar runs usually fire after wake; if the Mac was shut down, it waits for the next scheduled time. The job also **skips on battery** unless you pass `--allow-battery` (same for manual runs).

### Is it running?

```bash
python3 video-indexer/index_videos.py --status
```

Shows `status.txt` / `status.json` under `~/Documents/SocialMedia/video-index/` (state, current clip, X of Y, started / last finished) and whether `index_videos.py` is in `pgrep`. Nightly runs (`--notify`) also post a macOS notification at start and end with counts.

```bash
tail -f ~/Documents/SocialMedia/video-index/indexer.log
tail -f ~/Documents/SocialMedia/video-index/launchd.log
```

In Activity Monitor, look for a `python` process running `index_videos.py`.

### Where output goes

`~/Documents/SocialMedia/video-index/` (gitignored — do not commit):

| File | Purpose |
| --- | --- |
| `video_index.md` | Readable index (search, or paste into Grok for reel ideas) |
| `video_index.jsonl` | One clip per line, for scripts |
| `processed.sqlite` | Already-done log |
| `status.txt` / `status.json` | Live / last-run status |
| `indexer.log` / `launchd.log` | Run logs |

### Reset the log

```bash
rm ~/Documents/SocialMedia/video-index/processed.sqlite
# Optional — clear the written index too:
# rm ~/Documents/SocialMedia/video-index/video_index.md \
#    ~/Documents/SocialMedia/video-index/video_index.jsonl
```

### Before you run

- **iCloud / Google Drive online-only clips:** download first (right-click → Download Now), or the script can't read them.
- Edited clips (size/mtime change) are re-indexed as "(updated)".
- Files modified in the last minute are skipped (still copying).
- If Ollama isn't up, the indexer tries `open -a Ollama` (then `ollama serve`), waits ~20s, and falls back to transcribe-only if it still can't connect.
- **iPhone spatial audio (APAC):** newer iPhone `.mov` files often put undecodable APAC as the default audio stream, with AAC stereo beside it. The indexer maps the first decodable audio stream for Whisper; if none exist it warns `no decodable audio` and still indexes frames/vision.
