#!/usr/bin/env python3
"""Pick rough in/out points for a planned clip using index metadata."""

from __future__ import annotations

import re
from typing import Any


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold()).strip()


def _token_overlap(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9]+", _norm(a)))
    tb = set(re.findall(r"[a-z0-9]+", _norm(b)))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta)


def score_text_match(haystack: str, needle: str) -> float:
    """Return 0..1 similarity: exact phrase > token overlap."""
    h = _norm(haystack)
    n = _norm(needle)
    if not h or not n:
        return 0.0
    if n in h:
        return 1.0
    return _token_overlap(h, n)


def best_segment_for_moment(segments: list[dict], moment: str) -> dict | None:
    """Pick the whisper segment whose text best matches the moment hint."""
    if not segments or not moment:
        return None
    best = None
    best_score = 0.0
    for seg in segments:
        text = seg.get("text") or ""
        score = score_text_match(text, moment)
        if score > best_score:
            best_score = score
            best = seg
    if best is None or best_score < 0.25:
        return None
    return best


def best_frame_note_for_moment(frame_notes: list[dict], moment: str) -> dict | None:
    if not frame_notes or not moment:
        return None
    best = None
    best_score = 0.0
    for note in frame_notes:
        score = score_text_match(note.get("note") or "", moment)
        if score > best_score:
            best_score = score
            best = note
    if best is None or best_score < 0.25:
        return None
    return best


def clamp_range(start: float, end: float, duration: float | None) -> tuple[float, float]:
    start = max(0.0, float(start))
    end = float(end)
    if duration is not None and duration > 0:
        end = min(end, float(duration))
        start = min(start, end)
    if end < start:
        end = start
    return start, end


def apply_handles(start: float, end: float, handle: float, duration: float | None) -> tuple[float, float]:
    return clamp_range(start - handle, end + handle, duration)


def resolve_clip_trim(
    clip_plan: dict,
    index_rec: dict | None,
    *,
    handle_sec: float = 1.0,
    budget_sec: float | None = None,
) -> dict[str, Any]:
    """
    Decide in/out for one planned clip.

    Returns dict with: in, out, method, warnings (list), matched_text (optional).
    """
    warnings: list[str] = []
    duration = None
    segments: list[dict] = []
    frame_notes: list[dict] = []
    if index_rec:
        try:
            duration = float(index_rec["duration"]) if index_rec.get("duration") is not None else None
        except (TypeError, ValueError):
            duration = None
            warnings.append("index duration is not a number; treating as unknown")
        segments = list(index_rec.get("segments") or [])
        frame_notes = list(index_rec.get("frame_notes") or [])
    else:
        warnings.append("clip not found in index; cannot auto-trim without duration")

    explicit_in = clip_plan.get("in")
    explicit_out = clip_plan.get("out")
    moment = clip_plan.get("moment")

    # Explicit trims win.
    if explicit_in is not None or explicit_out is not None:
        start = float(explicit_in) if explicit_in is not None else 0.0
        if explicit_out is not None:
            end = float(explicit_out)
        elif duration is not None:
            end = float(duration)
        else:
            end = start
            warnings.append("out time missing and duration unknown; zero-length trim")
        start, end = clamp_range(start, end, duration)
        if duration is not None and explicit_out is not None and explicit_out > duration + 0.05:
            warnings.append(
                f"out {explicit_out:.2f}s is past clip duration {duration:.2f}s; clamped"
            )
        if end <= start:
            warnings.append("explicit trim is empty after clamping")
        return {
            "in": start,
            "out": end,
            "method": "explicit",
            "warnings": warnings,
            "matched_text": None,
        }

    # Moment hint via whisper segments (preferred) or frame notes.
    if moment:
        seg = best_segment_for_moment(segments, moment)
        if seg is not None:
            try:
                start = float(seg.get("start", 0))
                end = float(seg.get("end", start))
            except (TypeError, ValueError):
                start, end = 0.0, 0.0
                warnings.append("matched segment had invalid times")
            start, end = apply_handles(start, end, handle_sec, duration)
            if budget_sec is not None and end - start > budget_sec:
                mid = (start + end) / 2.0
                half = budget_sec / 2.0
                start, end = clamp_range(mid - half, mid + half, duration)
            return {
                "in": start,
                "out": end,
                "method": "moment_segment",
                "warnings": warnings,
                "matched_text": (seg.get("text") or "").strip() or None,
            }

        note = best_frame_note_for_moment(frame_notes, moment)
        if note is not None:
            try:
                t = float(note.get("time", 0))
            except (TypeError, ValueError):
                t = 0.0
                warnings.append("matched frame note had invalid time")
            # Frame notes are points — take a window around them.
            window = 4.0
            if budget_sec is not None:
                window = max(2.0, min(window, budget_sec))
            start, end = apply_handles(t - window / 2.0, t + window / 2.0, handle_sec, duration)
            if budget_sec is not None and end - start > budget_sec:
                start, end = clamp_range(t - budget_sec / 2.0, t + budget_sec / 2.0, duration)
            if not segments:
                warnings.append(
                    "no transcript segments in index; used frame note time for moment "
                    "(run --backfill-segments for better trims)"
                )
            return {
                "in": start,
                "out": end,
                "method": "moment_frame_note",
                "warnings": warnings,
                "matched_text": (note.get("note") or "").strip() or None,
            }

        warnings.append(f"moment {moment!r} not found in segments or frame notes")

    # Fall back: take from start (or remaining budget), with optional handles inward.
    if duration is None or duration <= 0:
        warnings.append("unknown duration; emitting 0–0 trim")
        return {
            "in": 0.0,
            "out": 0.0,
            "method": "unknown",
            "warnings": warnings,
            "matched_text": None,
        }

    start = 0.0
    end = float(duration)
    if budget_sec is not None and budget_sec > 0:
        end = min(end, start + budget_sec)
    # Small inward handles so cuts aren't hard against the file edge when possible.
    if handle_sec > 0 and end - start > 2 * handle_sec + 0.5:
        start += min(handle_sec, 0.5)
        end -= min(handle_sec, 0.5)
    start, end = clamp_range(start, end, duration)
    return {
        "in": start,
        "out": end,
        "method": "budget_or_full" if budget_sec is not None else "full_clip",
        "warnings": warnings,
        "matched_text": None,
    }


def allocate_budgets(clips: list[dict], target_length: float | None) -> list[float | None]:
    """
    Split target_length across clips that lack explicit in/out.
    Explicit clips consume from the budget first; remainder is split evenly.
    """
    if target_length is None or target_length <= 0:
        return [None] * len(clips)

    remaining = float(target_length)
    budgets: list[float | None] = [None] * len(clips)
    flexible = []
    for i, c in enumerate(clips):
        if c.get("in") is not None and c.get("out") is not None:
            used = max(0.0, float(c["out"]) - float(c["in"]))
            remaining -= used
            budgets[i] = used
        else:
            flexible.append(i)

    if not flexible:
        return budgets

    remaining = max(0.5, remaining)
    each = remaining / len(flexible)
    for i in flexible:
        budgets[i] = each
    return budgets
