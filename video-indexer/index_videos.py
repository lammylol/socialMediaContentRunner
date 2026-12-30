#!/usr/bin/env python3
"""
Local video indexer for any collection of video clips.

Walks a folder of clips, and for each NEW clip:
  1. reads duration + creation date (ffprobe)
  2. transcribes the audio (mlx_whisper, local, automatic language detection)
  3. grabs a few small frames (ffmpeg) and asks a local Ollama vision model
     for a one-line note on each
  4. asks Ollama for a 1-2 sentence summary + tags
Then appends the results to video_index.md and video_index.jsonl, and records
the clip in processed.sqlite so it is skipped next time (unless it changed).

Everything runs on your Mac. Nothing is uploaded anywhere.
Only the Python standard library is needed, plus mlx_whisper (for transcription).

Agent / research usage (aligned with my-ai loop conventions — see AGENTS.md):
  - State: processed.sqlite + video_index.{md,jsonl} under OUTPUT_DIR
  - Budget: --dry-run first, then --limit N for a smoke pass, then full run
  - Verify: check the new MD/JSONL entries before claiming success
  - Stop: Ctrl+C keeps progress; failed clips retry next run; lock prevents overlap
  - Never commit OUTPUT_DIR (see repo .gitignore / AGENTS.md)
"""

import argparse
import base64
import datetime as dt
import fcntl
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------- config ----
# Folder with your clips. Leave "" and pass the folder on the command line,
# or set the VIDEO_DIR environment variable.
VIDEO_DIR = ""

OUTPUT_DIR = os.path.expanduser("~/Movies/video-index")

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
VISION_MODEL = "gemma3:4b"          # or "qwen2.5vl:7b" (needs more RAM)
TEXT_MODEL = ""                     # "" = use the vision model for the summary too
OLLAMA_URL = "http://localhost:11434"

FRAME_COUNT = 5                     # frames per clip (4-6 is a good range)
FRAME_WIDTH = 512                   # pixels
WHISPER_LANGUAGE = None             # None = auto-detect. Or a language code such as "en".
MIN_FILE_AGE_SEC = 60               # skip files modified in the last minute (still copying)
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}
DEFAULT_BATCH_LIMIT = 50            # nightly install uses this; omit --limit for uncapped manual runs
STATUS_TXT = "status.txt"
STATUS_JSON = "status.json"
# Codecs ffmpeg commonly cannot decode (e.g. iPhone APAC spatial as default audio).
UNDECODEABLE_AUDIO_CODECS = frozenset({"", "apac", "none", "unknown"})
# Optional share mirror: set via --mirror-dir, VIDEO_INDEX_MIRROR_DIR, or config.local.json
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CONFIG_NAME = "config.local.json"
MIRROR_FILENAMES = ("video_index.md", "video_index.jsonl", "status.txt")
# -----------------------------------------------------------------------------

log = logging.getLogger("video-indexer")


def find_tool(name):
    """Find ffmpeg/ffprobe even when launchd runs with a minimal PATH."""
    p = shutil.which(name)
    if p:
        return p
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    return None


def fmt_duration(sec):
    if sec is None:
        return "?"
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ------------------------------------------------------------- discovery ----
def find_videos(root, output_dir):
    out_real = os.path.realpath(output_dir)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        # don't descend into hidden folders or our own output folder
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and os.path.realpath(os.path.join(dirpath, d)) != out_real
        ]
        for fn in filenames:
            if fn.startswith("."):
                continue
            if os.path.splitext(fn)[1].lower() in VIDEO_EXTS:
                found.append(os.path.join(dirpath, fn))
    found.sort()
    return found


class ProcessedLog:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS processed (
                   path TEXT NOT NULL,
                   size INTEGER NOT NULL,
                   mtime_ns INTEGER NOT NULL,
                   status TEXT NOT NULL,
                   processed_at TEXT NOT NULL,
                   PRIMARY KEY (path, size, mtime_ns)
               )"""
        )
        self.db.commit()

    def seen(self, path, size, mtime_ns):
        row = self.db.execute(
            "SELECT 1 FROM processed WHERE path=? AND size=? AND mtime_ns=?",
            (path, size, mtime_ns),
        ).fetchone()
        return row is not None

    def mark(self, path, size, mtime_ns, status):
        self.db.execute(
            "INSERT OR REPLACE INTO processed VALUES (?,?,?,?,?)",
            (path, size, mtime_ns, status, dt.datetime.now().isoformat(timespec="seconds")),
        )
        self.db.commit()


# ---------------------------------------------------------------- probe -----
def is_decodable_audio_codec(codec_name):
    """False for APAC / none / unknown — codecs ffmpeg often cannot decode."""
    c = (codec_name or "").lower().strip()
    return c not in UNDECODEABLE_AUDIO_CODECS


def _audio_codec_rank(codec_name):
    """Lower is better. Prefer AAC / PCM over exotic but still-decodable codecs."""
    c = (codec_name or "").lower()
    if c == "aac":
        return 0
    if c.startswith("pcm"):
        return 1
    if c in ("mp3", "opus", "flac", "alac", "vorbis", "wma", "mp2"):
        return 2
    return 3


def pick_decodable_audio_stream(streams):
    """
    From ffprobe streams, pick the first audio stream ffmpeg can decode.
    Skips codec_name apac/none/unknown (iPhone spatial default). Prefers aac/pcm.
    Returns {"index": int, "codec": str} or None.
    """
    candidates = []
    for s in streams or []:
        if s.get("codec_type") != "audio":
            continue
        codec = s.get("codec_name") or ""
        if not is_decodable_audio_codec(codec):
            continue
        idx = s.get("index")
        if idx is None:
            continue
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            continue
        candidates.append((_audio_codec_rank(codec), idx, codec.lower()))
    if not candidates:
        return None
    candidates.sort()
    _, idx, codec = candidates[0]
    return {"index": idx, "codec": codec}


def probe(path):
    ffprobe = find_tool("ffprobe")
    info = {
        "duration": None,
        "created": None,
        "has_audio": None,
        "audio_stream": None,  # {"index", "codec"} or None
    }
    if not ffprobe:
        raise RuntimeError("ffprobe not found. Run setup.sh (brew install ffmpeg).")
    # Full stream list (index + codec_name) so we can skip undecodable APAC defaults.
    r = subprocess.run(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
        capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        raise RuntimeError("ffprobe failed: " + r.stderr.strip()[:300])
    data = json.loads(r.stdout or "{}")
    fmt = data.get("format", {})
    try:
        info["duration"] = float(fmt.get("duration"))
    except (TypeError, ValueError):
        pass
    streams = data.get("streams", [])
    info["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
    info["audio_stream"] = pick_decodable_audio_stream(streams)
    created = (fmt.get("tags") or {}).get("creation_time")
    if not created:
        for s in streams:
            created = (s.get("tags") or {}).get("creation_time")
            if created:
                break
    if created:
        try:
            # ffprobe gives UTC like 2026-11-03T05:12:44.000000Z -> local time
            t = dt.datetime.fromisoformat(created.replace("Z", "+00:00"))
            if t.tzinfo:
                t = t.astimezone()
            info["created"] = t.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            info["created"] = created
    if not info["created"]:
        info["created"] = dt.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M") + " (file date)"
    return info


def extract_audio_wav(path, audio_stream, out_wav):
    """
    Extract one decodable audio stream to 16 kHz mono WAV for Whisper.
    Uses explicit -map 0:<index> so APAC defaults are never selected.
    """
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found. Run setup.sh (brew install ffmpeg).")
    idx = audio_stream["index"]
    r = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-i", path,
         "-map", f"0:{idx}", "-vn", "-sn", "-dn",
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-y", out_wav],
        capture_output=True, text=True, timeout=600,
    )
    if r.returncode != 0 or not os.path.exists(out_wav) or os.path.getsize(out_wav) == 0:
        detail = (r.stderr or "").strip()[:300]
        raise RuntimeError(f"ffmpeg audio extract (stream {idx}) failed: {detail}")
    return out_wav


# ----------------------------------------------------------- transcribe -----
def normalize_whisper_segments(raw_segments):
    """
    Keep timed segments for rough trimming / subtitles.
    Drops silence/hallucination segments Whisper marks as low confidence.
    Each kept item: {start, end, text}.
    """
    kept = []
    for s in raw_segments or []:
        nsp = s.get("no_speech_prob")
        lp = s.get("avg_logprob")
        if nsp is not None and lp is not None and nsp > 0.6 and lp < -1.0:
            continue
        txt = (s.get("text") or "").strip()
        if not txt:
            continue
        try:
            start = float(s.get("start", 0.0))
            end = float(s.get("end", start))
        except (TypeError, ValueError):
            continue
        if end < start:
            end = start
        kept.append({"start": round(start, 3), "end": round(end, 3), "text": txt})
    return kept


def transcribe(path, audio_stream):
    """
    Transcribe using a decodable audio stream.
    audio_stream: {"index", "codec"} from pick_decodable_audio_stream, or None.
    Returns text, language, note, and timed segments (list of {start, end, text}).
    """
    if not audio_stream:
        return {"text": "", "language": None, "note": "no decodable audio", "segments": []}
    import mlx_whisper  # lazy: only needed for real runs
    kwargs = {"path_or_hf_repo": WHISPER_MODEL, "verbose": None}
    if WHISPER_LANGUAGE:
        kwargs["language"] = WHISPER_LANGUAGE
    with tempfile.TemporaryDirectory(prefix="vidx_aud_") as tmp:
        wav = os.path.join(tmp, "audio.wav")
        try:
            extract_audio_wav(path, audio_stream, wav)
        except RuntimeError as e:
            log.warning("    %s", e)
            return {"text": "", "language": None, "note": "no decodable audio", "segments": []}
        log.info("    audio stream 0:%s (%s) -> wav for whisper",
                 audio_stream["index"], audio_stream.get("codec") or "?")
        res = mlx_whisper.transcribe(wav, **kwargs)
    raw_segments = res.get("segments") or []
    kept = normalize_whisper_segments(raw_segments)
    text = " ".join(s["text"] for s in kept).strip() if kept else (res.get("text") or "").strip()
    return {
        "text": text,
        "language": res.get("language"),
        "note": "" if text else "no speech detected",
        "segments": kept,
    }


# --------------------------------------------------------------- frames -----
def extract_frames(path, duration, tmpdir, count=FRAME_COUNT):
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found. Run setup.sh (brew install ffmpeg).")
    frames = []
    if duration and duration > 0:
        times = [duration * (i + 0.5) / count for i in range(count)]
    else:
        times = [0.0]
    for i, t in enumerate(times):
        out = os.path.join(tmpdir, f"frame_{i:02d}.jpg")
        # -an / -map 0:v:0: ignore APAC audio + mebx data; video only.
        r = subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", path,
             "-an", "-sn", "-dn", "-map", "0:v:0",
             "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "4", "-y", out],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            frames.append((t, out))
        else:
            log.warning("    frame at %ss failed: %s", round(t, 1), r.stderr.strip()[:200])
    return frames


# --------------------------------------------------------------- ollama -----
class OllamaError(RuntimeError):
    pass


def ollama_up(timeout=5):
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_ollama(wait_sec=20):
    """If Ollama isn't on localhost:11434, try to start it (app first, then `ollama serve`)."""
    global _OLLAMA_PROC
    if ollama_up():
        return True
    log.info("Ollama isn't reachable at %s; trying to start it.", OLLAMA_URL)

    def _wait_up(seconds):
        for _ in range(max(1, seconds)):
            time.sleep(1)
            if ollama_up():
                return True
        return ollama_up()

    # Prefer the macOS app when present (leaves the menu-bar app running; we don't kill it).
    app = "/Applications/Ollama.app"
    if sys.platform == "darwin" and os.path.isdir(app):
        log.info("Opening Ollama.app…")
        try:
            subprocess.run(["open", "-a", "Ollama"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("open -a Ollama failed: %s", e)
        if _wait_up(wait_sec):
            return True

    exe = find_tool("ollama") or (
        "/Applications/Ollama.app/Contents/Resources/ollama"
        if os.path.exists("/Applications/Ollama.app/Contents/Resources/ollama") else None
    )
    if not exe:
        log.warning("No ollama binary found.")
        return False
    log.info("Starting 'ollama serve' in the background…")
    try:
        _OLLAMA_PROC = subprocess.Popen(
            [exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as e:
        log.warning("Could not start ollama serve: %s", e)
        return False
    return _wait_up(wait_sec)


def stop_started_ollama():
    """Only stops a server *this process* started via `ollama serve` — not Ollama.app."""
    if _OLLAMA_PROC is not None and _OLLAMA_PROC.poll() is None:
        log.info("Stopping the Ollama server this run started.")
        _OLLAMA_PROC.terminate()
        try:
            _OLLAMA_PROC.wait(timeout=15)
        except subprocess.TimeoutExpired:
            _OLLAMA_PROC.kill()


_OLLAMA_PROC = None


def ollama_generate(model, prompt, images=None, timeout=300):
    body = {"model": model, "prompt": prompt, "stream": False,
            "options": {"temperature": 0.2}}
    if images:
        body["images"] = images
    req = urllib.request.Request(
        OLLAMA_URL + "/api/generate",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise OllamaError(f"Ollama HTTP {e.code}: {detail}")
    except Exception as e:
        raise OllamaError(f"Ollama request failed: {e}")
    return (data.get("response") or "").strip()


def one_line(s, limit=200):
    s = re.sub(r"\s+", " ", s or "").strip().strip('"')
    return s[:limit]


def describe_frames(frames):
    notes = []
    prompt = (
        "Describe what is happening in this image in ONE short line (under 15 words). "
        "Mention people, actions, and the place. Do not guess names. "
        "Reply with only that line."
    )
    for t, fp in frames:
        with open(fp, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        note = one_line(ollama_generate(VISION_MODEL, prompt, images=[b64]))
        notes.append({"time": round(t, 1), "note": note})
    return notes


def summarize(frame_notes, transcript, filename):
    model = TEXT_MODEL or VISION_MODEL
    notes = "\n".join(f"- {n['note']}" for n in frame_notes) or "(none)"
    tr = (transcript or "")[:3000] or "(no speech)"
    prompt = (
        f"You are cataloging {CONTENT_DESCRIPTION} so the creator can find ideas for reels and long videos.\n"
        f"Filename: {filename}\n"
        f"Notes on still frames from the clip:\n{notes}\n\n"
        f"Transcript of the audio:\n{tr}\n\n"
        "Write a summary of 1-2 sentences in English of what happens in the clip, "
        "then 3-5 short lowercase tags. Do not invent anything not supported by the notes or transcript.\n"
        'Reply ONLY with JSON like: {"summary": "...", "tags": ["tag1", "tag2", "tag3"]}'
    )
    raw = ollama_generate(model, prompt)
    summary, tags = "", []
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            summary = one_line(str(obj.get("summary", "")), 600)
            tags = [one_line(str(t), 40).lower() for t in (obj.get("tags") or []) if str(t).strip()][:5]
        except json.JSONDecodeError:
            pass
    if not summary:
        summary = one_line(raw, 600)
    return summary, tags


# --------------------------------------------------------------- output -----
# Merge short adjacent whisper segments so video_index.md stays readable.
MD_SEG_MERGE_GAP_SEC = 0.45
MD_SEG_MERGE_SHORT_SEC = 1.25
MD_SEG_MERGE_MAX_SEC = 8.0
MD_SEG_MERGE_MAX_CHARS = 220


def md_escape(s):
    return (s or "").replace("\r", "")


def merge_segments_for_md(segments):
    """
    Collapse very short adjacent whisper segments for readable Markdown.
    Does not mutate the source list / JSONL data.
    """
    if not segments:
        return []
    out = []
    for raw in segments:
        try:
            start = float(raw.get("start", 0.0))
            end = float(raw.get("end", start))
        except (TypeError, ValueError, AttributeError):
            continue
        text = (raw.get("text") if isinstance(raw, dict) else "") or ""
        text = str(text).strip()
        if not text:
            continue
        if end < start:
            end = start
        if not out:
            out.append({"start": start, "end": end, "text": text})
            continue
        prev = out[-1]
        gap = start - prev["end"]
        prev_dur = prev["end"] - prev["start"]
        cur_dur = end - start
        merged_dur = end - prev["start"]
        merged_len = len(prev["text"]) + 1 + len(text)
        can_merge = (
            gap <= MD_SEG_MERGE_GAP_SEC
            and merged_dur <= MD_SEG_MERGE_MAX_SEC
            and merged_len <= MD_SEG_MERGE_MAX_CHARS
            and (prev_dur < MD_SEG_MERGE_SHORT_SEC or cur_dur < MD_SEG_MERGE_SHORT_SEC or gap <= 0.05)
        )
        if can_merge:
            prev["end"] = max(prev["end"], end)
            prev["text"] = f"{prev['text']} {text}".strip()
        else:
            out.append({"start": start, "end": end, "text": text})
    return out


def format_record_md_lines(rec):
    """Markdown lines for one index record (no trailing blank)."""
    lines = []
    title = rec.get("filename") or os.path.basename(rec.get("path") or "") or "unknown"
    if rec.get("reindexed"):
        title += " (updated)"
    lines.append(f"## {title}")
    lines.append("")
    lines.append(f"- **Path:** {rec.get('path') or '?'}")
    lines.append(f"- **Recorded:** {rec.get('created') or '?'}")
    lines.append(f"- **Duration:** {fmt_duration(rec.get('duration'))}")
    if rec.get("summary"):
        lines.append(f"- **Summary:** {md_escape(rec['summary'])}")
    if rec.get("tags"):
        lines.append(f"- **Tags:** {', '.join(rec['tags'])}")
    if rec.get("frame_notes"):
        lines.append("- **Frame notes:**")
        for n in rec["frame_notes"]:
            t = fmt_duration(n.get("time"))
            lines.append(f"  - [{t}] frame: {md_escape(n.get('note'))}")
    elif rec.get("vision") == "skipped":
        lines.append("- **Frame notes:** (skipped)")
    tr = (rec.get("transcript") or "").strip()
    lang = f" ({rec['language']})" if rec.get("language") and tr else ""
    segs = merge_segments_for_md(rec.get("segments") or [])
    if segs:
        lines.append(f"- **Transcript{lang}:**")
        for s in segs:
            lines.append(f"  - [{fmt_duration(s['start'])}] {md_escape(s['text'])}")
    else:
        lines.append(f"- **Transcript{lang}:** {md_escape(tr) if tr else '(no speech)'}")
    if rec.get("warnings"):
        lines.append(f"- **Warnings:** {'; '.join(rec['warnings'])}")
    return lines


def append_outputs(output_dir, rec):
    """Append one record to video_index.jsonl (Markdown is rebuilt from JSONL later)."""
    jsonl = os.path.join(output_dir, "video_index.jsonl")
    with open(jsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def rewrite_md_from_jsonl(output_dir):
    """
    Atomically regenerate video_index.md from video_index.jsonl.
    Source of truth is the JSONL; call before mirroring so the share copy stays current.
    """
    output_dir = os.path.expanduser(output_dir)
    jsonl_path = os.path.join(output_dir, "video_index.jsonl")
    md_path = os.path.join(output_dir, "video_index.md")
    rows = load_jsonl_records(jsonl_path)
    lines = [
        "# Video index",
        "",
        "Auto-generated by index_videos.py from video_index.jsonl. "
        "Newest entries are at the bottom.",
        "",
    ]
    for i, rec in enumerate(rows):
        if i:
            lines.append("")
        lines.extend(format_record_md_lines(rec))
        lines.append("")
    body = "\n".join(lines)
    if not body.endswith("\n"):
        body += "\n"
    dstdir = os.path.dirname(md_path) or "."
    os.makedirs(dstdir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="vidx_md_", suffix=".tmp", dir=dstdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, md_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    log.info("Wrote Markdown index: %s (%d clip(s))", md_path, len(rows))
    return md_path


def load_jsonl_records(jsonl_path):
    """Load video_index.jsonl into a list of dicts (skips bad lines)."""
    rows = []
    if not os.path.isfile(jsonl_path):
        return rows
    with open(jsonl_path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                log.warning("Skipping bad JSONL line %s: %s", lineno, e)
    return rows


def rewrite_jsonl(jsonl_path, rows):
    """Atomically rewrite video_index.jsonl from a list of records."""
    dstdir = os.path.dirname(jsonl_path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix="vidx_jsonl_", suffix=".tmp", dir=dstdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for rec in rows:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, jsonl_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def needs_segment_backfill(rec):
    """True when a record has no usable timed segments field."""
    segs = rec.get("segments")
    if segs is None:
        return True
    if not isinstance(segs, list):
        return True
    return len(segs) == 0 and bool((rec.get("transcript") or "").strip())


def backfill_segments(output_dir, limit=None, force=False):
    """
    Re-transcribe clips that lack timed whisper segments, without redoing vision.
    Updates video_index.jsonl in place (latest row per filename gets segments;
    older duplicate rows for the same path/size/mtime are also patched when matched).
    """
    jsonl_path = os.path.join(output_dir, "video_index.jsonl")
    rows = load_jsonl_records(jsonl_path)
    if not rows:
        log.info("No index rows in %s", jsonl_path)
        return 0

    # Prefer the latest row per filename for deciding what to process.
    latest_by_name = {}
    for i, rec in enumerate(rows):
        name = rec.get("filename") or os.path.basename(rec.get("path") or "")
        if name:
            latest_by_name[name] = i

    targets = []
    for name, idx_row in latest_by_name.items():
        rec = rows[idx_row]
        if force or needs_segment_backfill(rec):
            targets.append((name, idx_row, rec))
    targets.sort(key=lambda t: t[0])
    if limit is not None:
        targets = targets[: max(0, int(limit))]

    if not targets:
        log.info("All indexed clips already have segments (nothing to backfill).")
        return 0

    log.info("Backfilling segments for %d clip(s)…", len(targets))
    updated = 0
    failed = 0
    for name, _idx_row, rec in targets:
        path = rec.get("path")
        if not path or not os.path.isfile(path):
            log.warning("  skip %s — media missing (%s)", name, path or "no path")
            failed += 1
            continue
        try:
            info = probe(path)
            tr = transcribe(path, info.get("audio_stream"))
        except Exception as e:
            log.warning("  fail %s — %s", name, e)
            failed += 1
            continue
        segs = tr.get("segments") or []
        text = tr.get("text") or ""
        lang = tr.get("language")
        # Patch every row with the same filename (keeps duplicates consistent).
        for row in rows:
            rname = row.get("filename") or os.path.basename(row.get("path") or "")
            if rname != name:
                continue
            row["segments"] = segs
            if text:
                row["transcript"] = text
            if lang:
                row["language"] = lang
            row["segments_backfilled_at"] = dt.datetime.now().isoformat(timespec="seconds")
            warns = list(row.get("warnings") or [])
            note = tr.get("note") or ""
            if note and note not in warns:
                warns.append(note)
            row["warnings"] = warns
        updated += 1
        log.info("  %s — %d segment(s)", name, len(segs))

    if updated:
        rewrite_jsonl(jsonl_path, rows)
        log.info("Wrote updated index: %s (%d updated, %d failed)", jsonl_path, updated, failed)
        try:
            rewrite_md_from_jsonl(output_dir)
        except Exception as e:
            log.warning("Markdown rebuild after backfill failed: %s", e)
        # Refresh mirror if configured (best-effort).
        try:
            mirror_dir = resolve_mirror_dir()
            if mirror_dir:
                mirror_index_files(output_dir, mirror_dir)
        except Exception as e:
            log.warning("Mirror after backfill failed: %s", e)
    else:
        log.info("No rows updated (%d failed)", failed)
    return 0 if failed == 0 else 1


def rebuild_md_only(output_dir, args=None):
    """Regenerate video_index.md from JSONL (no transcription / vision), then mirror."""
    jsonl_path = os.path.join(output_dir, "video_index.jsonl")
    if not os.path.isfile(jsonl_path):
        log.info("No JSONL index at %s — nothing to rebuild", jsonl_path)
        return 1
    rewrite_md_from_jsonl(output_dir)
    if args is not None:
        maybe_mirror(args, output_dir)
    else:
        try:
            mirror_dir = resolve_mirror_dir()
            if mirror_dir:
                mirror_index_files(output_dir, mirror_dir)
        except Exception as e:
            log.warning("Mirror after --rebuild-md failed: %s", e)
    return 0


# ----------------------------------------------------------------- main -----
def process_clip(path, st, args, previously_indexed):
    warnings = []
    info = probe(path)
    log.info("    duration %s, recorded %s", fmt_duration(info["duration"]), info["created"])

    tr = {"text": "", "language": None, "note": "", "segments": []}
    if args.skip_transcribe:
        tr["note"] = "transcription skipped"
    else:
        # Prefer AAC (etc.) over undecodable APAC default; warning only if none work.
        tr = transcribe(path, info.get("audio_stream"))
        log.info("    transcript: %s", (tr["text"][:80] + "...") if len(tr["text"]) > 80 else (tr["text"] or "(no speech)"))
    if tr.get("note"):
        warnings.append(tr["note"])

    frame_notes = []
    vision = "skipped"
    summary, tags = "", []
    if not args.skip_vision:
        vision = "done"
        with tempfile.TemporaryDirectory(prefix="vidx_") as tmp:
            frames = extract_frames(path, info["duration"], tmp)
            if not frames:
                warnings.append("no frames extracted")
            frame_notes = describe_frames(frames)
            for n in frame_notes:
                log.info("    %ss: %s", n["time"], n["note"])
        if not args.no_summary:
            try:
                summary, tags = summarize(frame_notes, tr["text"], os.path.basename(path))
            except OllamaError as e:
                warnings.append(f"summary failed: {e}")

    return {
        "filename": os.path.basename(path),
        "path": path,
        "size": st.st_size,
        "mtime": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        "created": info["created"],
        "duration": info["duration"],
        "summary": summary,
        "tags": tags,
        "frame_notes": frame_notes,
        "transcript": tr["text"],
        "segments": tr.get("segments") or [],
        "language": tr.get("language"),
        "vision": vision,
        "warnings": warnings,
        "reindexed": previously_indexed,
        "indexed_at": dt.datetime.now().isoformat(timespec="seconds"),
    }


def _fmt_elapsed(sec):
    sec = max(0, int(round(sec)))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def _append_log_line(output_dir, msg):
    print(msg, flush=True)
    if not os.path.isdir(output_dir):
        return
    try:
        with open(os.path.join(output_dir, "indexer.log"), "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} INFO {msg}\n")
    except OSError:
        pass


def on_ac_power():
    """True if plugged in (AC Power). Non-mac / pmset missing → treat as AC (don't block)."""
    if sys.platform != "darwin":
        return True
    pmset = find_tool("pmset") or "pmset"
    try:
        r = subprocess.run([pmset, "-g", "batt"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return True
    out = (r.stdout or "") + (r.stderr or "")
    if "AC Power" in out:
        return True
    if "Battery Power" in out:
        return False
    return True


def mac_notify(title, message):
    if sys.platform != "darwin":
        return
    # AppleScript strings: escape backslashes and quotes
    def esc(s):
        return (s or "").replace("\\", "\\\\").replace('"', '\\"')
    script = f'display notification "{esc(message)}" with title "{esc(title)}"'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


def write_status(output_dir, **fields):
    """Write status.txt + status.json. Merges with previous last_finished_at when not provided."""
    if not output_dir:
        return
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError:
        return
    prev = {}
    jp = os.path.join(output_dir, STATUS_JSON)
    if os.path.exists(jp):
        try:
            with open(jp, encoding="utf-8") as f:
                prev = json.load(f) or {}
        except (OSError, json.JSONDecodeError):
            prev = {}
    data = {
        "state": fields.get("state", prev.get("state", "idle")),
        "current_clip": fields.get("current_clip"),
        "progress": fields.get("progress"),  # "3/50" or None
        "index": fields.get("index"),
        "total": fields.get("total"),
        "started_at": fields.get("started_at", prev.get("started_at")),
        "last_finished_at": fields.get("last_finished_at", prev.get("last_finished_at")),
        "updated_at": _now_iso(),
        "pid": fields.get("pid", os.getpid() if fields.get("state") == "running" else None),
        "reason": fields.get("reason"),
        "processed_this_run": fields.get("processed_this_run"),
        "failed_this_run": fields.get("failed_this_run"),
        "remaining": fields.get("remaining"),
        "folder": fields.get("folder", prev.get("folder")),
    }
    # Clear transient fields when idle/skipped
    if data["state"] in ("idle", "skipped"):
        if "current_clip" not in fields:
            data["current_clip"] = None
        if "progress" not in fields:
            data["progress"] = None
        if data["state"] == "skipped" and fields.get("pid") is None:
            data["pid"] = None
        if data["state"] == "idle":
            data["pid"] = None
    try:
        with open(jp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        lines = [
            f"state: {data['state']}",
            f"updated_at: {data['updated_at']}",
        ]
        if data.get("started_at"):
            lines.append(f"started_at: {data['started_at']}")
        if data.get("last_finished_at"):
            lines.append(f"last_finished_at: {data['last_finished_at']}")
        if data.get("current_clip"):
            lines.append(f"current_clip: {data['current_clip']}")
        if data.get("progress"):
            lines.append(f"progress: {data['progress']}")
        if data.get("processed_this_run") is not None:
            lines.append(f"processed_this_run: {data['processed_this_run']}")
        if data.get("failed_this_run") is not None:
            lines.append(f"failed_this_run: {data['failed_this_run']}")
        if data.get("remaining") is not None:
            lines.append(f"remaining: {data['remaining']}")
        if data.get("reason"):
            lines.append(f"reason: {data['reason']}")
        if data.get("pid"):
            lines.append(f"pid: {data['pid']}")
        if data.get("folder"):
            lines.append(f"folder: {data['folder']}")
        with open(os.path.join(output_dir, STATUS_TXT), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def indexer_pids():
    """PIDs of other/running index_videos.py processes (best-effort)."""
    try:
        r = subprocess.run(
            ["pgrep", "-f", "index_videos.py"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    pids = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def print_status(output_dir):
    output_dir = os.path.expanduser(output_dir)
    jp = os.path.join(output_dir, STATUS_JSON)
    tp = os.path.join(output_dir, STATUS_TXT)
    print(f"status_dir: {output_dir}")
    if os.path.exists(tp):
        print("--- status.txt ---")
        try:
            with open(tp, encoding="utf-8") as f:
                print(f.read().rstrip())
        except OSError as e:
            print(f"(could not read status.txt: {e})")
    elif os.path.exists(jp):
        print("--- status.json ---")
        try:
            with open(jp, encoding="utf-8") as f:
                print(f.read().rstrip())
        except OSError as e:
            print(f"(could not read status.json: {e})")
    else:
        print("No status file yet (indexer has not run).")
    pids = indexer_pids()
    me = os.getpid()
    others = [p for p in pids if p != me]
    if others:
        print(f"process: running (pid {', '.join(str(p) for p in others)})")
    else:
        print("process: not running (no index_videos.py in pgrep)")
    return 0


# --------------------------------------------------------------- mirror -----
def local_config_path():
    override = (os.environ.get("VIDEO_INDEX_CONFIG") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(SCRIPT_DIR, LOCAL_CONFIG_NAME)


def load_local_config(path=None):
    """Load gitignored config.local.json if present. Returns dict (possibly empty)."""
    path = path or local_config_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as e:
        log.warning("Could not read local config %s: %s", path, e)
        return {}


def resolve_mirror_dir(no_mirror=False, mirror_dir=None, config=None):
    """
    Resolve share-mirror path, or None to skip.
    Order: --no-mirror / VIDEO_INDEX_NO_MIRROR → --mirror-dir → VIDEO_INDEX_MIRROR_DIR
    → config.local.json["mirror_dir"] → None (skip).
    """
    if no_mirror:
        return None
    env_off = (os.environ.get("VIDEO_INDEX_NO_MIRROR") or "").strip().lower()
    if env_off in ("1", "true", "yes"):
        return None
    raw = mirror_dir or os.environ.get("VIDEO_INDEX_MIRROR_DIR")
    if not raw:
        cfg = config if config is not None else load_local_config()
        raw = (cfg.get("mirror_dir") or "").strip() or None
    if not raw:
        return None
    return os.path.abspath(os.path.expanduser(raw))


def mirror_file_content_changed(src, dst):
    """True if dst is missing or bytes differ from src."""
    if not os.path.isfile(src):
        return False
    if not os.path.isfile(dst):
        return True
    try:
        if os.path.getsize(src) != os.path.getsize(dst):
            return True
        with open(src, "rb") as a, open(dst, "rb") as b:
            while True:
                ca, cb = a.read(65536), b.read(65536)
                if ca != cb:
                    return True
                if not ca:
                    return False
    except OSError:
        return True


def inplace_overwrite_file(src, dst):
    """
    Overwrite dst IN PLACE so cloud sync (e.g. Google Drive) keeps the same file ID.
    Stages bytes in a non-synced temp file, then opens the existing path with 'wb'.
    """
    dstdir = os.path.dirname(dst) or "."
    if not os.path.isdir(dstdir):
        raise FileNotFoundError(f"Mirror folder does not exist: {dstdir}")
    fd, tmp_path = tempfile.mkstemp(prefix="vidx_mirror_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp, open(src, "rb") as inp:
            shutil.copyfileobj(inp, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        if os.path.exists(dst):
            with open(tmp_path, "rb") as inp, open(dst, "wb") as out:
                shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
        else:
            shutil.copyfile(tmp_path, dst)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _mirror_log(output_dir, msg):
    if log.handlers or logging.getLogger().handlers:
        log.info("%s", msg)
    else:
        _append_log_line(output_dir, msg)


def mirror_index_files(output_dir, mirror_dir):
    """
    Copy video_index.md / .jsonl / status.txt into mirror_dir.
    In-place overwrite; only when content changed. Never copies sqlite/frames/logs.
    Mirror folder must already exist.
    """
    if not mirror_dir:
        return "disabled"
    output_dir = os.path.expanduser(output_dir)
    mirror_dir = os.path.abspath(os.path.expanduser(mirror_dir))
    if not os.path.isdir(mirror_dir):
        _mirror_log(
            output_dir,
            f"Mirror folder not found ({mirror_dir}) — skipping "
            "(create it, or fix mirror_dir in config.local.json / --mirror-dir)",
        )
        return "skipped_missing"
    copied = []
    for name in MIRROR_FILENAMES:
        src = os.path.join(output_dir, name)
        dst = os.path.join(mirror_dir, name)
        if not mirror_file_content_changed(src, dst):
            continue
        try:
            inplace_overwrite_file(src, dst)
            copied.append(name)
        except OSError as e:
            _mirror_log(output_dir, f"Mirror copy failed for {name}: {e}")
    if copied:
        _mirror_log(output_dir, f"Mirrored to {mirror_dir}: {', '.join(copied)}")
        return "copied:" + ",".join(copied)
    _mirror_log(output_dir, f"Mirror up to date at {mirror_dir} (no content changed)")
    return "unchanged"


def maybe_mirror(args, output_dir):
    if getattr(args, "dry_run", False):
        return "dry_run"
    if getattr(args, "no_mirror", False):
        return "disabled"
    mirror_dir = resolve_mirror_dir(
        no_mirror=False,
        mirror_dir=getattr(args, "mirror_dir", None),
    )
    if mirror_dir is None:
        _mirror_log(
            output_dir,
            "No mirror configured — skipping "
            "(set --mirror-dir, VIDEO_INDEX_MIRROR_DIR, or video-indexer/config.local.json)",
        )
        return "skipped_unconfigured"
    return mirror_index_files(output_dir, mirror_dir)


def finalize_index_outputs(args, output_dir, rebuild_md=True):
    """
    Refresh video_index.md from JSONL (when requested), then mirror.
    Always rebuild before mirror after index-changing runs so the share copy is current.
    """
    if getattr(args, "dry_run", False):
        return "dry_run"
    if rebuild_md and os.path.isfile(os.path.join(output_dir, "video_index.jsonl")):
        try:
            rewrite_md_from_jsonl(output_dir)
        except Exception as e:
            log.warning("Markdown rebuild failed: %s", e)
    return maybe_mirror(args, output_dir)



CONTENT_DESCRIPTION = "a video clip"
NOTIFICATION_TITLE = "Video indexer"


def apply_local_config(config):
    global OUTPUT_DIR, WHISPER_LANGUAGE, FRAME_COUNT
    mapping = {
        "video_dir": "VIDEO_DIR",
        "vision_model": "VISION_MODEL",
        "text_model": "TEXT_MODEL",
        "whisper_model": "WHISPER_MODEL",
        "ollama_url": "OLLAMA_URL",
        "content_description": "CONTENT_DESCRIPTION",
        "notification_title": "NOTIFICATION_TITLE",
    }
    for key in list(mapping) + ["output_dir", "mirror_dir"]:
        value = config.get(key)
        if value is not None and not isinstance(value, str):
            raise SystemExit("Local config field '{}' must be a string.".format(key))
    for key, name in mapping.items():
        value = config.get(key)
        if value:
            globals()[name] = value
    language = config.get("whisper_language")
    if language is not None:
        if not isinstance(language, str):
            raise SystemExit("Local config field 'whisper_language' must be a string or null.")
        WHISPER_LANGUAGE = language or None
    frames = config.get("frame_count")
    if frames is not None:
        if isinstance(frames, bool) or not isinstance(frames, int) or frames < 1:
            raise SystemExit("Local config field 'frame_count' must be a positive integer.")
        FRAME_COUNT = frames
    if config.get("output_dir"):
        OUTPUT_DIR = os.path.abspath(os.path.expanduser(config["output_dir"]))
    else:
        previous = os.path.expanduser("~/Documents/SocialMedia/video-index")
        if os.path.isdir(previous) and any(
            os.path.exists(os.path.join(previous, n))
            for n in ("processed.sqlite", "python_path.txt", "video_index.jsonl")
        ):
            OUTPUT_DIR = previous


def main():
    global VIDEO_DIR, OUTPUT_DIR, VISION_MODEL, TEXT_MODEL, FRAME_COUNT, WHISPER_MODEL

    t0 = time.time()
    apply_local_config(load_local_config())
    ap = argparse.ArgumentParser(description="Index video clips locally (transcribe + describe frames).")
    ap.add_argument("folder", nargs="?", help="Folder of clips (overrides VIDEO_DIR)")
    ap.add_argument("--output", help=f"Output folder (default {OUTPUT_DIR})")
    ap.add_argument("--limit", type=int,
                    help=f"Only process the first N new clips this run "
                         f"(nightly default via install_nightly.sh: {DEFAULT_BATCH_LIMIT}). "
                         "Omit for no cap on a manual run.")
    ap.add_argument("--dry-run", action="store_true", help="List new/skipped clips, change nothing")
    ap.add_argument("--skip-vision", action="store_true", help="Transcribe only; don't use Ollama")
    ap.add_argument("--skip-transcribe", action="store_true", help="Don't transcribe; frames/vision only")
    ap.add_argument("--no-summary", action="store_true", help="Skip the Ollama summary/tags call")
    ap.add_argument("--vision-model", help=f"Ollama vision model (default {VISION_MODEL})")
    ap.add_argument("--whisper-model", help=f"Whisper model (default {WHISPER_MODEL})")
    ap.add_argument("--frames", type=int, help=f"Frames per clip (default {FRAME_COUNT})")
    ap.add_argument("--force", action="store_true", help="Re-process clips even if already indexed")
    ap.add_argument("--allow-battery", action="store_true",
                    help="Run even when on battery power (default: skip unless on AC Power)")
    ap.add_argument("--notify", action="store_true",
                    help="Show a macOS notification at start and end (used by the nightly job)")
    ap.add_argument("--status", action="store_true",
                    help="Print status.txt/json and whether the indexer process is running, then exit")
    ap.add_argument("--mirror-dir",
                    help="Copy index md/jsonl + status.txt here after each run "
                         "(or set VIDEO_INDEX_MIRROR_DIR / config.local.json)")
    ap.add_argument("--no-mirror", action="store_true",
                    help="Do not mirror the index after the run")
    ap.add_argument("--sync-only", action="store_true",
                    help="Only mirror video_index.md/jsonl + status.txt, then exit")
    ap.add_argument("--backfill-segments", action="store_true",
                    help="Re-transcribe clips that lack timed whisper segments "
                         "(no vision). Updates video_index.jsonl in place, "
                         "then regenerates video_index.md.")
    ap.add_argument("--rebuild-md", action="store_true",
                    help="Regenerate video_index.md from the existing "
                         "video_index.jsonl (no transcription/vision), then mirror.")
    args = ap.parse_args()

    OUTPUT_DIR = os.path.expanduser(args.output or os.environ.get("OUTPUT_DIR") or OUTPUT_DIR)
    if args.status:
        return print_status(OUTPUT_DIR)

    if args.rebuild_md:
        handlers = [logging.StreamHandler(sys.stdout)]
        if os.path.isdir(OUTPUT_DIR):
            try:
                handlers.append(logging.FileHandler(os.path.join(OUTPUT_DIR, "indexer.log"),
                                                    encoding="utf-8"))
            except OSError:
                pass
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)
        return rebuild_md_only(OUTPUT_DIR, args)

    if args.backfill_segments:
        handlers = [logging.StreamHandler(sys.stdout)]
        if os.path.isdir(OUTPUT_DIR):
            try:
                handlers.append(logging.FileHandler(os.path.join(OUTPUT_DIR, "indexer.log"),
                                                    encoding="utf-8"))
            except OSError:
                pass
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)
        if args.whisper_model:
            WHISPER_MODEL = args.whisper_model
        return backfill_segments(OUTPUT_DIR, limit=args.limit, force=args.force)

    if args.sync_only:
        handlers = [logging.StreamHandler(sys.stdout)]
        if os.path.isdir(OUTPUT_DIR):
            try:
                handlers.append(logging.FileHandler(os.path.join(OUTPUT_DIR, "indexer.log"),
                                                    encoding="utf-8"))
            except OSError:
                pass
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)
        if args.no_mirror:
            log.info("Mirror disabled (--no-mirror)")
            return 0
        result = maybe_mirror(args, OUTPUT_DIR)
        log.info("sync-only done (%s)", result)
        return 0

    if args.vision_model:
        VISION_MODEL = args.vision_model
    if args.whisper_model:
        WHISPER_MODEL = args.whisper_model
    if args.frames:
        FRAME_COUNT = max(1, args.frames)

    folder = args.folder or os.environ.get("VIDEO_DIR") or VIDEO_DIR
    if not folder:
        ap.error("No clip folder given. Pass it as an argument, set VIDEO_DIR, or set video_dir in config.local.json.")
    folder = os.path.abspath(os.path.expanduser(folder))

    # Battery guard (manual and nightly). Override with --allow-battery.
    if not args.dry_run and not args.allow_battery and not on_ac_power():
        msg = ("On battery power — skipping this run (plug in, or pass --allow-battery). "
               "Nothing written.")
        _append_log_line(OUTPUT_DIR, msg)
        write_status(OUTPUT_DIR, state="skipped", reason="battery", folder=folder,
                     last_finished_at=_now_iso())
        if args.notify:
            mac_notify(NOTIFICATION_TITLE, "Skipped: on battery")
        maybe_mirror(args, OUTPUT_DIR)
        return 0

    if not os.path.isdir(folder):
        # External drive unplugged / not mounted: skip cleanly so nightly launchd isn't an error.
        msg = (f"Clip folder not found (is the external drive mounted?): {folder}. "
               "Skipping this run — nothing written.")
        _append_log_line(OUTPUT_DIR, msg)
        write_status(OUTPUT_DIR, state="skipped", reason="folder_missing", folder=folder,
                     last_finished_at=_now_iso())
        if args.notify:
            mac_notify(NOTIFICATION_TITLE, "Skipped: clips drive not mounted")
        maybe_mirror(args, OUTPUT_DIR)
        return 0

    db_path = os.path.join(OUTPUT_DIR, "processed.sqlite")
    if not args.dry_run:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout)]
    if not args.dry_run:
        handlers.append(logging.FileHandler(os.path.join(OUTPUT_DIR, "indexer.log"), encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)

    # one run at a time (e.g. nightly job + manual run)
    if not args.dry_run:
        lock_f = open(os.path.join(OUTPUT_DIR, ".indexer.lock"), "w")
        try:
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log.warning("Another indexer run is in progress; exiting.")
            return 0

    log.info("Scanning %s", folder)
    videos = find_videos(folder, OUTPUT_DIR)
    seen = set()
    known_paths = set()
    if os.path.exists(db_path):
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for p, size, mt in con.execute("SELECT path, size, mtime_ns FROM processed"):
                seen.add((p, size, mt))
                known_paths.add(p)
        except sqlite3.Error:
            pass
        con.close()
    plog = None if args.dry_run else ProcessedLog(db_path)

    todo_all, skipped, recent = [], 0, 0
    now = time.time()
    for p in videos:
        try:
            st = os.stat(p)
        except OSError as e:
            log.warning("Can't stat %s: %s", p, e)
            continue
        if not args.force and (p, st.st_size, st.st_mtime_ns) in seen:
            skipped += 1
            continue
        if now - st.st_mtime < MIN_FILE_AGE_SEC:
            recent += 1
            log.info("  waiting (modified <%ss ago, maybe still copying): %s", MIN_FILE_AGE_SEC, p)
            continue
        todo_all.append((p, st))

    new_total = len(todo_all)
    log.info("Found %d videos: %d already indexed, %d recently modified, %d new",
             len(videos), skipped, recent, new_total)
    if args.limit is not None:
        todo = todo_all[: max(0, args.limit)]
        log.info("Batch limit %d -> processing %d of %d new (rest wait for next run)",
                 args.limit, len(todo), new_total)
    else:
        todo = todo_all

    if args.dry_run:
        for p, st in todo:
            tag = " (changed, will re-index)" if p in known_paths else ""
            print(f"  NEW  {p}  [{st.st_size / 1e6:.1f} MB]{tag}")
        remaining_after = max(0, new_total - len(todo))
        print(f"Dry run: {len(todo)} clip(s) would be processed this run; "
              f"{remaining_after} would remain. Nothing written.")
        return 0

    started_at = _now_iso()
    batch_n = len(todo)

    if not todo:
        elapsed = _fmt_elapsed(time.time() - t0)
        log.info("--- run summary ---")
        log.info("processed_this_run=0 remaining=0 elapsed=%s", elapsed)
        log.info("Nothing new to do.")
        write_status(OUTPUT_DIR, state="idle", folder=folder, started_at=started_at,
                     last_finished_at=_now_iso(), processed_this_run=0, failed_this_run=0,
                     remaining=0, reason="nothing_new")
        if args.notify:
            mac_notify(NOTIFICATION_TITLE, "Nothing new to index")
        finalize_index_outputs(args, OUTPUT_DIR, rebuild_md=True)
        return 0

    if not args.skip_vision and not ensure_ollama(wait_sec=20):
        log.warning(
            "Ollama still not reachable at %s after start attempts — "
            "falling back to skip-vision for this run (transcribe only).",
            OLLAMA_URL,
        )
        args.skip_vision = True

    write_status(OUTPUT_DIR, state="running", folder=folder, started_at=started_at,
                 index=0, total=batch_n, progress=f"0/{batch_n}", pid=os.getpid())
    if args.notify:
        mac_notify(NOTIFICATION_TITLE, f"Starting batch of {batch_n} clip(s)")

    ok, failed = 0, 0
    for i, (p, st) in enumerate(todo, 1):
        log.info("[%d/%d] %s", i, len(todo), p)
        write_status(OUTPUT_DIR, state="running", folder=folder, started_at=started_at,
                     current_clip=p, index=i, total=batch_n, progress=f"{i}/{batch_n}",
                     processed_this_run=ok, failed_this_run=failed,
                     remaining=max(0, new_total - ok), pid=os.getpid())
        try:
            rec = process_clip(p, st, args, previously_indexed=p in known_paths)
            append_outputs(OUTPUT_DIR, rec)
            # Only successful clips are recorded — failures stay unmarked and retry next run.
            plog.mark(p, st.st_size, st.st_mtime_ns, "ok")
            ok += 1
        except KeyboardInterrupt:
            log.warning("Interrupted. Progress so far is saved; re-run to continue.")
            stop_started_ollama()
            remaining = max(0, new_total - ok)
            elapsed = _fmt_elapsed(time.time() - t0)
            log.info("--- run summary ---")
            log.info("processed_this_run=%d failed=%d remaining≈%d elapsed=%s",
                     ok, failed, remaining, elapsed)
            write_status(OUTPUT_DIR, state="idle", folder=folder, started_at=started_at,
                         last_finished_at=_now_iso(), processed_this_run=ok,
                         failed_this_run=failed, remaining=remaining, reason="interrupted")
            if args.notify:
                mac_notify(NOTIFICATION_TITLE,
                           f"Interrupted: {ok} done, ~{remaining} left")
            finalize_index_outputs(args, OUTPUT_DIR, rebuild_md=(ok > 0))
            return 130
        except Exception as e:
            failed += 1
            log.error("    FAILED %s: %s (will retry next run)", p, e)

    stop_started_ollama()
    # Remaining = new clips not successfully indexed this run (batch leftover + failures).
    remaining = max(0, new_total - ok)
    elapsed = _fmt_elapsed(time.time() - t0)
    log.info("--- run summary ---")
    log.info("processed_this_run=%d failed=%d remaining=%d elapsed=%s",
             ok, failed, remaining, elapsed)
    log.info("skipped_already=%d recent=%d output=%s", skipped, recent, OUTPUT_DIR)
    log.info("index_md=%s", os.path.join(OUTPUT_DIR, "video_index.md"))
    if failed:
        log.info("next: re-run to retry failures; use --dry-run to list remaining")
    elif remaining:
        log.info("next: re-run (or wait for nightly) to continue the backlog")
    write_status(OUTPUT_DIR, state="idle", folder=folder, started_at=started_at,
                 last_finished_at=_now_iso(), processed_this_run=ok, failed_this_run=failed,
                 remaining=remaining, progress=f"{ok}/{batch_n}")
    if args.notify:
        mac_notify(NOTIFICATION_TITLE,
                   f"Done: {ok} indexed, {failed} failed, {remaining} remaining ({elapsed})")
    finalize_index_outputs(args, OUTPUT_DIR, rebuild_md=True)
    return 1 if failed and not ok else 0


if __name__ == "__main__":
    sys.exit(main())
