#!/usr/bin/env python3
"""
Build DaVinci Resolve-ready timelines from an edit plan + video_index.jsonl.

Writes per video (into the configured timelines output folder):
  - <slug>.fcpxml   FCPXML 1.9 for File > Import > Timeline
  - <slug>.en.srt   English subtitles timed to the timeline
  - <slug>.ko.srt   Korean subtitles when provided or --translate ko
  - preview.mp4     optional low-res check render (--preview)
  - media/          optional symlinks to source clips (--bin)

Nothing is uploaded. Resolve Free cannot be driven by scripts — import is manual.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys

from edit_plan import PlanError, find_video, load_plan_file, slugify_title
from fcpxml_export import (
    apply_timeline_timing,
    build_fcpxml,
    choose_timeline_rate,
    probe_media,
    validate_fcpxml_structure,
)
from rough_trim import allocate_budgets, resolve_clip_trim
from srt_export import (
    captions_to_timeline_cues,
    cues_to_srt,
    segments_to_timeline_cues,
    translate_cues_ollama,
)

# Reuse local settings / indexer helpers when available.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import index_videos as idx  # noqa: E402

log = logging.getLogger("make-timelines")


def default_timelines_dir(config: dict | None = None) -> str:
    cfg = config if config is not None else idx.load_local_config()
    env = (os.environ.get("TIMELINES_DIR") or "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    raw = (cfg.get("timelines_dir") or "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.expanduser("~/Movies/video-timelines")


def load_index(jsonl_path: str) -> dict[str, dict]:
    """Map basename -> latest index record (later lines win)."""
    by_name: dict[str, dict] = {}
    if not os.path.isfile(jsonl_path):
        log.warning("Index not found: %s", jsonl_path)
        return by_name
    with open(jsonl_path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                log.warning("Skipping bad JSONL line %s: %s", lineno, e)
                continue
            name = rec.get("filename") or os.path.basename(rec.get("path") or "")
            if not name:
                continue
            by_name[name] = rec
            # Also index by case-insensitive key for DJI vs dji quirks.
            by_name.setdefault(name.lower(), rec)
    return by_name


def lookup_index(index: dict[str, dict], filename: str) -> dict | None:
    if filename in index:
        return index[filename]
    return index.get(filename.lower())


def resolve_media_path(rec: dict | None, filename: str, warnings: list[str]) -> str | None:
    if not rec:
        warnings.append(f"unknown filename (not in index): {filename}")
        return None
    path = rec.get("path")
    if not path:
        warnings.append(f"{filename}: index entry has no path")
        return None
    if not os.path.isfile(path):
        warnings.append(
            f"{filename}: media missing at indexed path "
            f"(is the drive plugged in?): {path}"
        )
        return None
    return path


def build_video_timeline(
    video: dict,
    index: dict[str, dict],
    *,
    translate_ko: bool = False,
    text_model: str = "",
) -> dict:
    """
    Resolve trims and assemble export payloads for one planned video.
    Returns dict with clips, warnings, fcpxml_clips, srt cues, etc.
    """
    warnings: list[str] = []
    budgets = allocate_budgets(video["clips"], video.get("target_length"))
    resolved = []
    timeline_cursor = 0.0

    for i, clip_plan in enumerate(video["clips"]):
        filename = clip_plan["filename"]
        rec = lookup_index(index, filename)
        path_warnings: list[str] = []
        path = resolve_media_path(rec, filename, path_warnings)
        warnings.extend(path_warnings)

        trim = resolve_clip_trim(
            clip_plan,
            rec,
            handle_sec=float(video.get("handle_sec") or 1.0),
            budget_sec=budgets[i],
        )
        warnings.extend(f"{filename}: {w}" for w in trim["warnings"])

        media = {}
        if path:
            media = probe_media(path)
            # Prefer live probe duration when available.
            if media.get("duration") is not None and rec is not None:
                # Re-clamp if probe disagrees wildly — keep trim but warn.
                try:
                    pd = float(media["duration"])
                    idur = float(rec["duration"]) if rec.get("duration") is not None else pd
                    if abs(pd - idur) > 1.0:
                        warnings.append(
                            f"{filename}: probe duration {pd:.2f}s differs from "
                            f"index {idur:.2f}s"
                        )
                except (TypeError, ValueError):
                    pass

        duration = None
        if media.get("duration") is not None:
            duration = float(media["duration"])
        elif rec and rec.get("duration") is not None:
            try:
                duration = float(rec["duration"])
            except (TypeError, ValueError):
                duration = None

        # If media is missing, still emit a placeholder path for FCPXML so the
        # user can relink — use the indexed path when present.
        export_path = path or (rec.get("path") if rec else None) or filename

        item = {
            "filename": filename,
            "path": export_path,
            "in": trim["in"],
            "out": trim["out"],
            "method": trim["method"],
            "matched_text": trim.get("matched_text"),
            "notes": clip_plan.get("notes"),
            "duration": duration if duration is not None else max(trim["out"], trim["in"] + 0.1),
            "width": media.get("width"),
            "height": media.get("height"),
            "has_audio": media.get("has_audio", True) if path else True,
            "has_video": media.get("has_video", True) if path else True,
            "media_ok": bool(path),
            "fps": media.get("fps"),
            "fps_num": media.get("fps_num"),
            "fps_den": media.get("fps_den"),
            "rate": media.get("rate"),
            "timecode": media.get("timecode"),
            "tc_frames": media.get("tc_frames") or 0,
            "tc_drop": bool(media.get("tc_drop")),
            "timeline_start": timeline_cursor,
            "segments": list((rec or {}).get("segments") or []),
            "transcript": (rec or {}).get("transcript") or "",
        }
        timeline_cursor += max(0.0, item["out"] - item["in"])
        resolved.append(item)

    # Quantize placements onto the timeline frame grid before SRT + FCPXML so
    # subtitle cues and asset-clip offsets share the same boundaries.
    tl_rate = choose_timeline_rate(resolved)
    apply_timeline_timing(resolved, tl_rate)
    total_duration = sum(float(c.get("timeline_duration") or 0.0) for c in resolved)
    if total_duration <= 0:
        total_duration = timeline_cursor

    # English SRT: plan captions.en, else whisper segments on the timeline.
    captions = video.get("captions") or {}
    if captions.get("en"):
        en_cues = captions_to_timeline_cues(captions["en"], total_duration)
        en_source = "plan"
    else:
        en_cues = segments_to_timeline_cues(resolved)
        en_source = "segments" if en_cues else "none"
        if not en_cues:
            # Fall back to whole-clip transcript chunks.
            fallback = []
            for item in resolved:
                text = (item.get("transcript") or "").strip()
                if not text:
                    continue
                dur = float(item.get("timeline_duration") or 0.0)
                if dur <= 0:
                    dur = max(0.5, item["out"] - item["in"])
                fallback.append({
                    "start": item["timeline_start"],
                    "end": item["timeline_start"] + dur,
                    "text": text,
                })
            en_cues = fallback
            en_source = "transcript" if fallback else "none"

    ko_cues = []
    ko_source = "none"
    if captions.get("ko"):
        ko_cues = captions_to_timeline_cues(captions["ko"], total_duration)
        ko_source = "plan"
    elif translate_ko and en_cues:
        model = text_model or idx.TEXT_MODEL or idx.VISION_MODEL
        if not idx.ensure_ollama():
            warnings.append("Ollama not available; skipped Korean translation")
        else:
            try:
                ko_cues = translate_cues_ollama(
                    en_cues,
                    target_lang="ko",
                    model=model,
                    ollama_url=idx.OLLAMA_URL,
                    generate_fn=lambda m, p: idx.ollama_generate(m, p),
                )
                ko_source = "translate"
            except idx.OllamaError as e:
                warnings.append(f"Korean translation failed: {e}")

    fcpxml = build_fcpxml(
        project_name=video["title"],
        aspect=video["aspect"],
        clips=resolved,
        timeline_rate=tl_rate,
    )
    struct_problems = validate_fcpxml_structure(fcpxml)
    for p in struct_problems:
        warnings.append(f"FCPXML check: {p}")

    return {
        "video": video,
        "clips": resolved,
        "total_duration": total_duration,
        "fcpxml": fcpxml,
        "en_srt": cues_to_srt(en_cues),
        "ko_srt": cues_to_srt(ko_cues) if ko_cues else "",
        "en_source": en_source,
        "ko_source": ko_source,
        "warnings": warnings,
        "struct_ok": not struct_problems,
    }


def write_bin_symlinks(out_dir: str, clips: list[dict]) -> None:
    media_dir = os.path.join(out_dir, "media")
    os.makedirs(media_dir, exist_ok=True)
    for clip in clips:
        if not clip.get("media_ok"):
            continue
        src = clip["path"]
        dest = os.path.join(media_dir, clip["filename"])
        if os.path.lexists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        try:
            os.symlink(src, dest)
        except OSError as e:
            log.warning("Could not symlink %s: %s", clip["filename"], e)


def render_preview(out_path: str, clips: list[dict]) -> bool:
    """Concatenate trimmed clips into a low-res preview with ffmpeg."""
    ffmpeg = idx.find_tool("ffmpeg")
    if not ffmpeg:
        log.warning("ffmpeg not found; skipping preview")
        return False
    usable = [c for c in clips if c.get("media_ok") and (c["out"] - c["in"]) > 0.05]
    if not usable:
        log.warning("No online clips to preview")
        return False

    import tempfile

    with tempfile.TemporaryDirectory(prefix="vidx_prev_") as tmp:
        parts = []
        for i, clip in enumerate(usable):
            part = os.path.join(tmp, f"part_{i:03d}.mp4")
            # Scale to 540p-ish, mute exotic audio issues by remuxing AAC.
            ss = clip["in"]
            dur = clip["out"] - clip["in"]
            cmd = [
                ffmpeg, "-nostdin", "-y",
                "-ss", f"{ss:.3f}", "-t", f"{dur:.3f}",
                "-i", clip["path"],
                "-an", "-sn", "-dn", "-map", "0:v:0",
                "-vf", "scale=540:-2",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-pix_fmt", "yuv420p",
                part,
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if r.returncode != 0 or not os.path.isfile(part):
                log.warning(
                    "Preview segment failed for %s: %s",
                    clip["filename"], (r.stderr or "")[:200],
                )
                continue
            parts.append(part)
        if not parts:
            return False
        listing = os.path.join(tmp, "concat.txt")
        with open(listing, "w", encoding="utf-8") as f:
            for p in parts:
                # ffmpeg concat demuxer: escape single quotes
                esc = p.replace("'", "'\\''")
                f.write(f"file '{esc}'\n")
        cmd = [
            ffmpeg, "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", listing,
            "-c", "copy", out_path,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            log.warning("Preview concat failed: %s", (r.stderr or "")[:300])
            return False
    return os.path.isfile(out_path)


def export_video(
    result: dict,
    timelines_dir: str,
    *,
    make_bin: bool = False,
    preview: bool = False,
) -> str:
    video = result["video"]
    slug = slugify_title(video["title"])
    out_dir = os.path.join(timelines_dir, slug)
    os.makedirs(out_dir, exist_ok=True)

    fcpxml_path = os.path.join(out_dir, f"{slug}.fcpxml")
    with open(fcpxml_path, "w", encoding="utf-8") as f:
        f.write(result["fcpxml"])

    en_path = os.path.join(out_dir, f"{slug}.en.srt")
    with open(en_path, "w", encoding="utf-8") as f:
        f.write(result["en_srt"])

    if result["ko_srt"]:
        ko_path = os.path.join(out_dir, f"{slug}.ko.srt")
        with open(ko_path, "w", encoding="utf-8") as f:
            f.write(result["ko_srt"])

    meta = {
        "title": video["title"],
        "type": video["type"],
        "aspect": video["aspect"],
        "total_duration": result["total_duration"],
        "clips": [
            {
                "filename": c["filename"],
                "in": c["in"],
                "out": c["out"],
                "method": c["method"],
                "media_ok": c["media_ok"],
                "matched_text": c.get("matched_text"),
            }
            for c in result["clips"]
        ],
        "en_source": result["en_source"],
        "ko_source": result["ko_source"],
        "warnings": result["warnings"],
    }
    with open(os.path.join(out_dir, f"{slug}.meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write("\n")

    if make_bin:
        write_bin_symlinks(out_dir, result["clips"])
    if preview:
        preview_path = os.path.join(out_dir, "preview.mp4")
        if render_preview(preview_path, result["clips"]):
            log.info("Wrote preview %s", preview_path)
        else:
            log.warning("Preview not written")

    return out_dir


def main(argv=None) -> int:
    idx.apply_local_config(idx.load_local_config())
    ap = argparse.ArgumentParser(
        description="Build Resolve-ready FCPXML timelines from an edit plan + video index.",
    )
    ap.add_argument("--plan", required=True, help="Path to plan YAML/JSON")
    ap.add_argument("--video", help="Export only this video title")
    ap.add_argument("--all", action="store_true", help="Export every video in the plan")
    ap.add_argument(
        "--index",
        help="Path to video_index.jsonl (default: <output_dir>/video_index.jsonl)",
    )
    ap.add_argument(
        "--timelines-dir",
        help="Output folder for timelines (default: config timelines_dir or ~/Movies/video-timelines)",
    )
    ap.add_argument(
        "--translate",
        choices=("ko",),
        help="Translate English cues to this language via local Ollama (default: off)",
    )
    ap.add_argument(
        "--bin",
        action="store_true",
        help="Also write a media/ folder of symlinks to source clips",
    )
    ap.add_argument(
        "--preview",
        action="store_true",
        help="Also render a low-res preview.mp4 with ffmpeg",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve trims and print warnings without writing files",
    )
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not args.all and not args.video:
        ap.error("Pass --all or --video \"Title\"")

    try:
        plan = load_plan_file(args.plan)
    except PlanError as e:
        log.error("%s", e)
        return 2

    if args.video:
        video = find_video(plan, args.video)
        if not video:
            titles = ", ".join(v["title"] for v in plan["videos"])
            log.error("Video %r not in plan. Available: %s", args.video, titles)
            return 2
        videos = [video]
    else:
        videos = list(plan["videos"])

    output_dir = os.path.expanduser(
        os.environ.get("OUTPUT_DIR") or idx.OUTPUT_DIR
    )
    index_path = args.index or os.path.join(output_dir, "video_index.jsonl")
    index = load_index(index_path)
    n_unique = len({rec.get("filename") for rec in index.values() if rec.get("filename")})
    log.info("Loaded %d clip(s) from %s", n_unique, index_path)

    timelines_dir = args.timelines_dir or default_timelines_dir()
    translate_ko = args.translate == "ko"

    exit_code = 0
    for video in videos:
        log.info("Building timeline: %s", video["title"])
        result = build_video_timeline(
            video,
            index,
            translate_ko=translate_ko,
            text_model=idx.TEXT_MODEL,
        )
        for w in result["warnings"]:
            log.warning("%s", w)
        if not result["struct_ok"]:
            exit_code = 1
        log.info(
            "  %d clip(s), duration %.1fs, en=%s ko=%s",
            len(result["clips"]),
            result["total_duration"],
            result["en_source"],
            result["ko_source"],
        )
        for c in result["clips"]:
            log.info(
                "  - %s  %.2f–%.2f  [%s]%s",
                c["filename"],
                c["in"],
                c["out"],
                c["method"],
                "" if c["media_ok"] else "  (media missing)",
            )
        if args.dry_run:
            continue
        out_dir = export_video(
            result,
            timelines_dir,
            make_bin=args.bin,
            preview=args.preview,
        )
        log.info("Wrote %s", out_dir)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
