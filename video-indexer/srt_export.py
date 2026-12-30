#!/usr/bin/env python3
"""Write SubRip (.srt) subtitle files timed to a timeline."""

from __future__ import annotations

import re
from typing import Iterable


def format_srt_timestamp(seconds: float) -> str:
    if seconds is None or seconds < 0:
        seconds = 0.0
    total_ms = int(round(float(seconds) * 1000.0))
    hours, rem = divmod(total_ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def parse_srt_timestamp(value: str) -> float:
    m = re.fullmatch(
        r"(\d{2}):(\d{2}):(\d{2})[,.](\d{1,3})",
        value.strip(),
    )
    if not m:
        raise ValueError(f"Bad SRT timestamp: {value!r}")
    h, mi, s, frac = m.groups()
    ms = int(frac.ljust(3, "0")[:3])
    return int(h) * 3600 + int(mi) * 60 + int(s) + ms / 1000.0


def cues_to_srt(cues: Iterable[dict]) -> str:
    """
    cues: iterable of {start, end, text}
    """
    blocks = []
    n = 0
    for cue in cues:
        text = (cue.get("text") or "").strip()
        if not text:
            continue
        start = float(cue["start"])
        end = float(cue["end"])
        if end <= start:
            end = start + 0.5
        n += 1
        blocks.append(
            f"{n}\n{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}\n{text}\n"
        )
    return "\n".join(blocks) + ("\n" if blocks else "")


def parse_srt(text: str) -> list[dict]:
    """Parse a SubRip (.srt) string into [{start, end, text}, ...]."""
    cues: list[dict] = []
    blocks = re.split(r"\n\s*\n", (text or "").strip())
    for block in blocks:
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip() != ""]
        if len(lines) < 2:
            continue
        # Optional numeric index on the first line.
        if re.fullmatch(r"\d+", lines[0].strip()) and len(lines) >= 3:
            timing = lines[1]
            body = lines[2:]
        else:
            timing = lines[0]
            body = lines[1:]
        m = re.match(
            r"(\d{2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{1,3})",
            timing.strip(),
        )
        if not m:
            continue
        body_text = "\n".join(body).strip()
        if not body_text:
            continue
        cues.append({
            "start": parse_srt_timestamp(m.group(1)),
            "end": parse_srt_timestamp(m.group(2)),
            "text": body_text,
        })
    return cues


def split_caption_paragraphs(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    if parts:
        return parts
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines or []


def captions_to_timeline_cues(text: str, total_duration: float) -> list[dict]:
    """Spread caption paragraphs evenly across the timeline duration."""
    parts = split_caption_paragraphs(text)
    if not parts:
        return []
    total = max(0.5, float(total_duration or 0.5))
    each = total / len(parts)
    cues = []
    for i, part in enumerate(parts):
        start = i * each
        end = (i + 1) * each if i < len(parts) - 1 else total
        cues.append({"start": start, "end": end, "text": part})
    return cues


def segments_to_timeline_cues(
    clips: list[dict],
    *,
    language: str | None = None,
) -> list[dict]:
    """
    Map per-clip whisper segments onto timeline time.

    Each clip dict needs: timeline_start, in, out, segments (optional list).
    Segments outside the clip's in/out are skipped; times are shifted onto the timeline.
    """
    cues = []
    for clip in clips:
        t0 = float(clip.get("timeline_start") or 0.0)
        cin = float(clip["in"])
        cout = float(clip["out"])
        for seg in clip.get("segments") or []:
            try:
                s = float(seg.get("start", 0))
                e = float(seg.get("end", s))
            except (TypeError, ValueError):
                continue
            if e <= cin or s >= cout:
                continue
            s_clamped = max(s, cin)
            e_clamped = min(e, cout)
            text = (seg.get("text") or "").strip()
            if language and seg.get("language") and seg.get("language") != language:
                continue
            if not text:
                continue
            cues.append({
                "start": t0 + (s_clamped - cin),
                "end": t0 + (e_clamped - cin),
                "text": text,
            })
    return cues


def translate_cues_ollama(
    cues: list[dict],
    *,
    target_lang: str,
    model: str,
    ollama_url: str,
    generate_fn=None,
) -> list[dict]:
    """
    Translate cue texts with a local Ollama model.
    generate_fn(model, prompt) -> str, optional injection for tests.
    """
    if not cues:
        return []
    if generate_fn is None:
        # Lazy import to keep this module usable without the indexer loaded.
        import index_videos as idx

        def generate_fn(model_name, prompt):  # noqa: F811
            # Temporarily point OLLAMA_URL if needed — caller should set globals.
            return idx.ollama_generate(model_name, prompt)

    lang_name = {"ko": "Korean", "en": "English"}.get(target_lang, target_lang)
    out = []
    for cue in cues:
        prompt = (
            f"Translate the following subtitle line into {lang_name}. "
            "Reply with ONLY the translation, no quotes or explanation.\n\n"
            f"{cue['text']}"
        )
        try:
            translated = (generate_fn(model, prompt) or "").strip()
        except Exception as e:
            translated = ""
            cue = dict(cue)
            cue["translate_error"] = str(e)
        if not translated:
            translated = cue["text"]
        out.append({**cue, "text": translated})
    return out
