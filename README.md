# socialMediaContentRunner

Free, local tools that turn video clips into searchable metadata: transcripts, frame notes, summaries, and tags. Use that index yourself or give it to an LLM to help choose footage. The indexer runs on your Mac and does not upload your clips.

## Getting started

Requires an Apple Silicon Mac.

1. Clone the repository and enter its directory:

   ```bash
   git clone https://github.com/lammylol/socialMediaContentRunner.git
   cd socialMediaContentRunner
   ```

2. Set up the indexer. This can take a while the first time because it downloads local models. Setup also enables the privacy hooks.

   ```bash
   bash video-indexer/setup.sh
   ```

3. Optionally save your own settings:

   ```bash
   cp video-indexer/config.example.json video-indexer/config.local.json
   ```

   Edit the copied file and fill in your paths: `video_dir` for clips, `output_dir` for the index, and `mirror_dir` for an existing shared folder. Leave a path empty to use its default or skip that feature.

4. Check the results on a few clips:

   ```bash
   PY="$(cat "$(python3 video-indexer/local_settings.py output)/python_path.txt")"
   "$PY" video-indexer/index_videos.py "/path/to/clips" --dry-run
   "$PY" video-indexer/index_videos.py "/path/to/clips" --limit 5
   ```

5. Optionally schedule a nightly run:

   ```bash
   bash video-indexer/install_nightly.sh "/path/to/clips"
   ```

## Keep it private

This repository is intended to be reusable by anyone who clones it. Keep personal settings only in gitignored local files such as `video-indexer/config.local.json`. Do not commit emails, names, personal paths, cloud-storage links or identifiers, credentials, videos, transcripts, or generated indexes. Keep `video-indexer/config.example.json` limited to generic values.

- **GitHub Actions:** the [Privacy and tests workflow](.github/workflows/privacy.yml) runs on every push and pull request. It checks current files and the full history, including commit messages and author emails.
- **Local hooks:** run `bash scripts/install-hooks.sh` once per clone (`setup.sh` also tries to enable them). The hooks check staged files, commit messages, and commits before pushing. They require [Gitleaks](https://github.com/gitleaks/gitleaks): install it with `brew install gitleaks`. Alternatively, run `bash scripts/install-gitleaks.sh ~/.local/bin` and put that directory on your PATH. If Gitleaks is missing, the checks fail rather than skip secret detection.
- **Manual check:** run `python3 scripts/privacy_check.py` for both current files and history, or add `--tree`, `--staged`, or `--history`. The output shows where a problem is without printing the private value.
- **Additional private terms:** optionally create a gitignored `privacy.local.json` in the repository root containing a JSON list of names or phrases to block locally, for example `["My private project"]`. This file is never uploaded, so GitHub Actions will not know those additional terms.
- **Git identity:** use your GitHub noreply email for commits (`git config user.email`).

The checks detect email addresses, Google Drive and Docs links and identifiers, absolute home and external-drive paths, cloud-storage paths, API keys and tokens, and private output files. Use relative paths, `~/...`, or `/path/to/...` in documentation and tests.

These checks cannot recognize every kind of personal information, so review your changes before committing. GitHub Actions runs only after code has been pushed. Repository owners should also enable secret scanning and push protection and make the privacy check required for the default branch. If something private is pushed, revoke any exposed credentials first; a later commit does not remove it from history.

## Local configuration

Priority is: command-line arguments, then environment variables, then `video-indexer/config.local.json`, then built-in defaults. Set `VIDEO_INDEX_CONFIG` to use a configuration file stored elsewhere.

| Setting | Meaning | When empty or omitted |
| --- | --- | --- |
| `video_dir` | Folder containing clips | Pass a folder on the command line |
| `output_dir` | Where to store the index, logs, and processing history | `~/Movies/video-index` |
| `mirror_dir` | Existing folder to receive copies of the index | Mirroring disabled |
| `timelines_dir` | Where to write Resolve FCPXML / SRT exports | `~/Movies/video-timelines` |
| `notification_title` | Title of macOS notifications | Video indexer |
| `content_description` | Phrase describing the clip in the summary prompt | a video clip |
| `whisper_language` | Transcription language code, such as `en` | Automatic detection |
| `whisper_model`, `vision_model`, `text_model` | Local transcription and description models | Defaults in the example file |
| `ollama_url` | Ollama server address | Local Ollama server |
| `rvm_dir` | Local RobustVideoMatting clone (for `tools/cutout.sh`) | `~/RobustVideoMatting` (or `RVM_DIR`) |
| `whisper_bin` | Path to the `mlx_whisper` executable (for `tools/subtitle_final.sh`) | Indexer venv, `~/whisper-env`, or `PATH` (or `WHISPER_BIN`) |
| `frame_count` | Number of frames to describe per clip | 5 |
| `nightly_limit`, `nightly_hour` | Nightly batch size and hour (0–23) | 50 clips at 2:00 AM |
| `launchd_label` | Name of the macOS scheduled job | `org.local.videoindexer` |
| `legacy_launchd_labels` | Additional old scheduled-job names to remove | Detect previous jobs automatically |

Existing installations: if the previous default output folder, `~/Documents/SocialMedia/video-index`, already contains an index, it continues to be used unless you configure another output folder. Installing or uninstalling the nightly job removes previous indexer jobs automatically, including those installed under an older name. If you customized `launchd_label`, keep that setting until you uninstall the job.

---

An optional reference for agent and research work is the [my-ai](https://github.com/lammylol/my-ai) workflow guide. You don't need it to run this project.

## Video indexer

Scans a clips folder, skips clips already in a SQLite log, transcribes with `mlx_whisper`, grabs frames with ffmpeg, describes them with a local Ollama vision model, and appends to `video_index.md` / `video_index.jsonl`. A launchd job can run a batch every night.

### Setup (one time, Apple Silicon Mac)

```bash
cd video-indexer
bash setup.sh
```

Installs ffmpeg / Ollama if needed, pulls `gemma3:4b`, ensures `mlx-whisper`, and creates `~/Movies/video-index/`. Safe to re-run. Python path is saved in that folder's `python_path.txt`.

### Run it manually

Use the Python from setup if it printed a venv path (or `$(cat ~/Movies/video-index/python_path.txt)`).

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

Useful flags: `--skip-vision`, `--allow-battery`, `--vision-model qwen2.5vl:7b`, `--force`, `--status`, `--sync-only`, `--rebuild-md`, `--no-mirror`, `--mirror-dir`.

### Auto-run every night

One command (drive must be plugged in so the path resolves):

```bash
bash video-indexer/install_nightly.sh "/path/to/clips"
```

Optional: `--limit 50` (default), `--hour 2` (2:00 AM), `--mirror-dir DIR`, `--no-mirror`. Idempotent — re-running updates and reloads the job.

```bash
bash video-indexer/uninstall_nightly.sh
```

### External drive

On macOS, external drives are mounted in the system volumes directory. In Terminal, drag the clips folder from Finder onto the window to paste the path.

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

Shows `status.txt` / `status.json` under `~/Movies/video-index/` (state, current clip, X of Y, started / last finished) and whether `index_videos.py` is in `pgrep`. Nightly runs (`--notify`) also post a macOS notification at start and end with counts.

```bash
tail -f ~/Movies/video-index/indexer.log
tail -f ~/Movies/video-index/launchd.log
```

In Activity Monitor, look for a `python` process running `index_videos.py`.

### Share the latest index

After each run, the indexer can mirror `video_index.md`, `video_index.jsonl`, and `status.txt` into a folder you choose (often a Google Drive for desktop folder). Files are overwritten **in place** so share links stay valid. `processed.sqlite` and frames are never mirrored.

There is **no personal default path in the repo**. Configure one of:

1. Copy the example and edit it (gitignored — never commit):

```bash
cp video-indexer/config.example.json video-indexer/config.local.json
# set "mirror_dir" to your real share folder path
```

2. Or pass `--mirror-dir "/path/to/share/folder"` / set `VIDEO_INDEX_MIRROR_DIR`.
3. Or `--no-mirror` to disable.

If nothing is configured, mirroring is skipped with a log line.

One-off sync (no indexing):

```bash
python3 video-indexer/index_videos.py --sync-only
```

Keep the mirrored folder restricted to the people who need it. The Mac must be on (and online) for the local copy + sync.

### Where output goes

`~/Movies/video-index/` (gitignored — do not commit):

| File | Purpose |
| --- | --- |
| `video_index.md` | Readable index (search, or paste into an LLM for reel ideas) |
| `video_index.jsonl` | One clip per line, for scripts |
| `processed.sqlite` | Already-done log |
| `status.txt` / `status.json` | Live / last-run status |
| `indexer.log` / `launchd.log` | Run logs |

### Reset the log

```bash
rm ~/Movies/video-index/processed.sqlite
# Optional — clear the written index too:
# rm ~/Movies/video-index/video_index.md \
#    ~/Movies/video-index/video_index.jsonl
```

### Before you run

- **Cloud online-only clips:** download first (right-click → Download Now), or the script can't read them.
- Edited clips (size/mtime change) are re-indexed as "(updated)".
- Files modified in the last minute are skipped (still copying).
- If Ollama isn't up, the indexer tries `open -a Ollama` (then `ollama serve`), waits ~20s, and falls back to transcribe-only if it still can't connect.
- **iPhone spatial audio (APAC):** newer iPhone `.mov` files often put undecodable APAC as the default audio stream, with AAC stereo beside it. The indexer maps the first decodable audio stream for Whisper; if none exist it warns `no decodable audio` and still indexes frames/vision.

## Resolve timelines

Turn an edit plan plus `video_index.jsonl` into DaVinci Resolve Free–ready timelines. Resolve cannot be driven by outside scripts, so you import each FCPXML by hand.

### 1. Write a plan

See [`plans/example.yaml`](plans/example.yaml) and [`plans/README.md`](plans/README.md). Copy to a gitignored personal file:

```bash
cp plans/example.yaml plans/my-project.local.yaml
# edit titles + clip filenames (basenames from your index)
```

Each video has a title, `type` (`reel` / `long`), `aspect` (`9:16` / `16:9`), optional `target_length`, and an ordered `clips` list. Per clip you can set explicit `in` / `out` seconds, a `moment` hint (matched against timed transcript segments or frame notes), and free-form `notes`.

### 2. Prefer timed whisper segments

New index runs store `segments` (`start` / `end` / `text`) beside the plain `transcript`. The readable `video_index.md` shows timestamped lines from those segments (for example `[0:12] we're moving`), falling back to the plain transcript when segments are missing. After each index run and after a segments backfill, the Markdown is regenerated from the JSONL before mirroring.

Older indexes can backfill once — see [Saving and using timelines](#saving-and-using-timelines). For clips indexed before timed segments existed:

```bash
"$PY" video-indexer/index_videos.py --backfill-segments
# optional: --limit 20   or   --force  (re-transcribe even when segments exist)
```

Rebuild only the Markdown from an existing JSONL (seconds; no Whisper / vision), then mirror if configured:

```bash
"$PY" video-indexer/index_videos.py --rebuild-md
```

### 3. Generate timelines

```bash
"$PY" video-indexer/make_timelines.py --plan plans/my-project.local.yaml --all
"$PY" video-indexer/make_timelines.py --plan plans/my-project.local.yaml --video "Harbor Morning Reel"
```

Useful flags: `--dry-run`, `--bin` (symlink folder of sources), `--preview` (low-res ffmpeg MP4), `--translate ko` (optional Korean SRT via local Ollama; off by default), `--timelines-dir`, `--index`.

YAML plans need PyYAML (`pip install pyyaml`; `setup.sh` installs it). JSON plans work with the standard library only.

### 4. Import in DaVinci Resolve Free

See [Saving and using timelines](#saving-and-using-timelines) for the short import checklist (timeline + SRT + relink).

### Saving and using timelines

Practical notes for anyone who clones the repo. Keep personal paths only in gitignored `config.local.json`.

**1. Where timelines are saved**

Default output is `~/Movies/video-timelines`. Override with `timelines_dir` in `video-indexer/config.local.json`, or pass `--timelines-dir` for one run:

```json
{
  "timelines_dir": "~/Videos/timelines"
}
```

```bash
# one-liner after copying config.example.json → config.local.json
python3 -c 'import json,pathlib; p=pathlib.Path("video-indexer/config.local.json"); d=json.loads(p.read_text()) if p.exists() else {}; d["timelines_dir"]="~/Videos/timelines"; p.write_text(json.dumps(d, indent=2)+"\n")'
```

Layout per video: `<timelines_dir>/<slug>/` with `<slug>.fcpxml`, `<slug>.en.srt`, optional `<slug>.ko.srt`, and `<slug>.meta.json` (plus optional `media/` / `preview.mp4`). Moving an existing output folder is fine; media paths inside the FCPXML are absolute, so if the drive/folder of the source clips changed, relink in Resolve (timeline files themselves do not need rewriting).

**2. One-time segment backfill**

Indexes made before timed segments existed: run `--backfill-segments` (new clips get segments automatically on normal index runs). The updated index is written only at the **end** of the run — on a large library, batch with `--limit N` (each batch saves; the next skips clips that already have segments). On macOS, `caffeinate -i` keeps the machine awake during long batches:

```bash
caffeinate -i "$PY" video-indexer/index_videos.py --backfill-segments --limit 50
```

**3. How trimming picks ranges**

- Explicit `in` / `out` on a clip always win.
- A `moment` hint keeps the matching spoken segment (plus handles). That suits reels/shorts; for long videos it is usually too tight — omit `moment` (or set explicit in/out) so whole clips stay within `target_length` (budget split evenly across clips that need it).
- Frame notes are **5 evenly spaced** snapshots per clip and are the fallback when there is no speech (or no segments yet).

**4. Using the outputs in Resolve Free**

1. **File → Import → Timeline…** (macOS: ⌘⇧I) → pick the `.fcpxml`.
2. Keep **Automatically set project settings** and **Automatically import source clips into media pool**, then OK.
3. Import captions with **File → Import → Subtitle** (or drag `.en.srt` / `.ko.srt` onto a subtitle track). Plan-level `captions` are spread evenly across the timeline — nudge/resync in Resolve if the pacing looks off.
4. If clips are red (drive unplugged or moved): Media Pool → select → right-click → **Clip Operations → Relink Selected Clips…** → choose the folder that holds the footage.

Resolve matches FCPXML media by path **and** by source timecode / frame rate. The exporter probes each clip with ffprobe and writes per-asset `frameDuration` plus `asset`/`asset-clip` start times from the embedded timecode (including drop-frame 29.97). Declaring `start="0s"` or `1/30s` for camera MP4s that start at a non-zero TC is a common reason Resolve reports “clips were not yet found” even when the files exist.

### Limits and caveats

- FCPXML **1.9** with media referenced only via `<media-rep kind="original-media" src="file://…">` — works with Resolve 18/19/20 Free in practice; newer Final Cut–only versions are avoided on purpose.
- Timeline size follows aspect (`1080×1920` or `1920×1080`). Sequence frame rate follows the sources (for example 29.97 / `1001/30000s` when clips are 29.97). Mixed rates keep a plurality timeline rate; HEVC / multi-audio iPhone clips still depend on Resolve’s decoders; the exporter does not transcode sources.
- Rough trims are starting points. Missing clips (unplugged drive) and unknown filenames produce warnings and still write a timeline you can relink; they do not crash the command.
- Subtitles are sidecars (`.srt`), not burned into the FCPXML. Cue times use the same frame-quantized timeline offsets as the FCPXML. Attach them in Resolve if you want them on the timeline.
- Apple’s public FCPXML DTD URL was not available for automated validation here; tests check well-formed XML, rational times, clip order, offsets, probed 29.97 DF fixtures, and media-rep-only src.

## Helper tools

Small Mac workflows that sit beside the indexer. They keep the proven command sequences intact and take paths from env / `video-indexer/config.local.json` instead of hard-coded personal folders. Third-party code and weights stay outside this repo — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### When to use which

| Tool | Use when |
| --- | --- |
| `tools/cutout.sh` | You need a **voice-over person cutout** (transparent ProRes) to overlay on another background in Resolve. |
| `tools/subtitle_final.sh` | The edit is **already exported**. Hand trims in Resolve invalidate pre-generated timeline `.srt` files, so transcribe the finished movie for matching timing. |

### Person cutout (`cutout.sh`)

Uses an external [RobustVideoMatting](https://github.com/PeterL1n/RobustVideoMatting) install (GPL-3.0 — you clone/download it; this repo does not vendor it).

```bash
# One-time: clone RVM, create its venv, install deps, download official weights
bash tools/setup_rvm.sh
# optional: export RVM_DIR=~/RobustVideoMatting   # or set rvm_dir in config.local.json

bash tools/cutout.sh "/path/to/clip.MP4"
# non-Apple Silicon / no MPS:  bash tools/cutout.sh "/path/to/clip.MP4" --device cpu
```

Writes `<name>_cutout.mov` next to the clip (ProRes 4444 with alpha). In DaVinci Resolve: import the `.mov` and put it on a **video track above** the background.

Requires `ffmpeg` / `ffprobe` on `PATH`.

### Final-export subtitles (`subtitle_final.sh`)

```bash
# Optional dedicated venv (if the indexer venv does not already have mlx-whisper):
python3 -m venv ~/whisper-env
~/whisper-env/bin/pip install mlx-whisper

bash tools/subtitle_final.sh "/path/to/final.mov"
# options: --model M  --width 16  --lines 1  --ko
```

Defaults match the proven workflow: `mlx-community/whisper-small.en-mlx`, word timestamps on, max line width 16, one line. Writes `<name>.srt` beside the video. With `--ko`, also writes `<name>.ko.srt` by translating each cue through the local Ollama helper (same timings).

Resolution order for `mlx_whisper`: `WHISPER_BIN` → `whisper_bin` in config → indexer venv (`python_path.txt` / `output_dir/venv`) → `~/whisper-env/bin/mlx_whisper` → `PATH`.

In Resolve: **File → Import → Subtitle**, then drag onto a subtitle track.

## Tests

```bash
python3 -m pip install pyyaml   # needed for YAML plan tests
python3 video-indexer/test_audio_stream.py
python3 video-indexer/test_mirror.py
python3 video-indexer/test_index_md.py
python3 video-indexer/test_local_settings.py
python3 video-indexer/test_timelines.py
python3 tools/test_helpers.py
python3 scripts/test_privacy_check.py
python3 scripts/privacy_check.py
```
