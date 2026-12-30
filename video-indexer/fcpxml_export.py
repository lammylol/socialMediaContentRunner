#!/usr/bin/env python3
"""Build FCPXML 1.9 timelines that DaVinci Resolve Free can import.

Resolve matches imported FCPXML media by path/filename and by source
timecode + frame rate. Camera MP4s (DJI, Sony, many phones) often carry a
non-zero embedded start timecode and NTSC rates such as 30000/1001 (29.97 DF).
Declaring asset start=\"0s\" or frameDuration=\"1/30s\" makes Resolve treat those
files as missing even when the file:// path is correct.

Authoritative notes followed here:
- Blackmagic forum (spacesimon / Uli Plank): Resolve reads embedded MP4
  timecode; XML that claims 00:00:00:00 will not auto-link
  (https://forum.blackmagicdesign.com/viewtopic.php?f=21&t=210859).
- Creative Video Tips: FCPX→Resolve offline media is usually a start-TC
  mismatch, not a bad path
  (https://creativevideotips.com/tutorials/final-cut-pro-to-davinci-resolve-xml-workflow).
- FCPXML resources: media location belongs on <media-rep src>, not on <asset>
  (https://fileformats.org/video/editing/fcpxml/resources/).
- FCPXML timing: rational times; 29.97 uses frameDuration 1001/30000s;
  asset-clip/@start is absolute source timecode
  (https://fcp.cafe/developers/fcpxml/, SpliceKit FCPXML reference).
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from urllib.parse import quote
from xml.dom import minidom

# Fallback when no clip reports a usable rate.
DEFAULT_RATE = Fraction(30, 1)

# Timeline aspect → pixel size (frame rate chosen from sources).
ASPECT_SIZE = {
    "16:9": {"width": 1920, "height": 1080},
    "9:16": {"width": 1080, "height": 1920},
}

# Common exact rates we snap near-misses onto.
_KNOWN_RATES = (
    Fraction(24000, 1001),
    Fraction(24, 1),
    Fraction(25, 1),
    Fraction(30000, 1001),
    Fraction(30, 1),
    Fraction(50, 1),
    Fraction(60000, 1001),
    Fraction(60, 1),
)

_TC_RE = re.compile(
    r"^(?P<h>\d{1,2}):(?P<m>\d{2}):(?P<s>\d{2})(?P<sep>[:;])(?P<f>\d{1,2})$"
)


@dataclass(frozen=True)
class MediaRate:
    """Frames-per-second as an exact rational (num/den)."""

    num: int
    den: int = 1

    def __post_init__(self):
        if self.num <= 0 or self.den <= 0:
            raise ValueError(f"Invalid media rate {self.num}/{self.den}")

    @classmethod
    def from_fraction(cls, value: Fraction) -> "MediaRate":
        value = Fraction(value).limit_denominator(100_000)
        return cls(value.numerator, value.denominator)

    @classmethod
    def from_ffprobe_rate(cls, text: str | None) -> "MediaRate | None":
        if not text or text in ("0/0", "N/A"):
            return None
        text = str(text).strip()
        try:
            if "/" in text:
                a, b = text.split("/", 1)
                num, den = int(a), int(b)
                if den == 0 or num <= 0:
                    return None
                return cls.from_fraction(Fraction(num, den))
            fps = float(text)
            if fps <= 0:
                return None
            return snap_rate(fps)
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    @property
    def fraction(self) -> Fraction:
        return Fraction(self.num, self.den)

    @property
    def fps(self) -> float:
        return float(self.fraction)

    @property
    def frame_duration(self) -> Fraction:
        """Duration of one frame in seconds (den/num)."""
        return Fraction(self.den, self.num)

    @property
    def is_ntsc(self) -> bool:
        return self.den == 1001 and self.num in (24000, 30000, 60000)

    @property
    def tc_base(self) -> int:
        """Nominal frames-per-timecode-second (30 for 29.97, 24 for 23.976)."""
        return int(round(self.fps))

    @property
    def drop_frame_default(self) -> bool:
        # SMPTE drop-frame exists for 29.97 / 59.94 only.
        return self.den == 1001 and self.num in (30000, 60000)

    def frame_duration_attr(self) -> str:
        fd = self.frame_duration
        if fd.numerator == 1 and fd.denominator > 0:
            return f"1/{fd.denominator}s"
        return f"{fd.numerator}/{fd.denominator}s"

    def format_name(self, width: int, height: int, *, vertical: bool = False) -> str:
        label = _rate_label(self)
        if vertical or height > width:
            return f"FFVideoFormat{width}x{height}p{label}"
        # Prefer Apple-style names when they match common presets.
        if width == 1920 and height == 1080:
            return f"FFVideoFormat1080p{label}"
        if width == 1280 and height == 720:
            return f"FFVideoFormat720p{label}"
        return f"FFVideoFormat{width}x{height}p{label}"


def _rate_label(rate: MediaRate) -> str:
    if rate == MediaRate(24000, 1001):
        return "2398"
    if rate == MediaRate(24, 1):
        return "24"
    if rate == MediaRate(25, 1):
        return "25"
    if rate == MediaRate(30000, 1001):
        return "2997"
    if rate == MediaRate(30, 1):
        return "30"
    if rate == MediaRate(50, 1):
        return "50"
    if rate == MediaRate(60000, 1001):
        return "5994"
    if rate == MediaRate(60, 1):
        return "60"
    # Fallback: integer-ish fps without a decimal point in the name.
    return str(int(round(rate.fps)))


def snap_rate(fps: float) -> MediaRate:
    """Snap a float fps (or near-miss) onto a known exact rate when close."""
    if fps is None or fps <= 0:
        return MediaRate.from_fraction(DEFAULT_RATE)
    best = None
    best_err = None
    for known in _KNOWN_RATES:
        err = abs(float(known) - float(fps))
        if best_err is None or err < best_err:
            best = known
            best_err = err
    # Within ~0.05 fps of a known rate → snap (covers 29.970 vs 30000/1001).
    if best is not None and best_err is not None and best_err < 0.05:
        return MediaRate.from_fraction(best)
    return MediaRate.from_fraction(Fraction(fps).limit_denominator(1001))


def frames_to_fcpxml_time(frames: int, rate: MediaRate) -> str:
    """Express an integer frame count as an FCPXML rational time at `rate`."""
    if frames <= 0:
        return "0s"
    # N frames * (den/num) seconds = (N * den) / num
    num = frames * rate.den
    den = rate.num
    frac = Fraction(num, den)
    if frac.denominator == 1:
        return f"{frac.numerator}s"
    return f"{frac.numerator}/{frac.denominator}s"


def seconds_to_frames(seconds: float, rate: MediaRate) -> int:
    if seconds is None or seconds <= 0:
        return 0
    return max(0, int(round(float(seconds) * rate.fps)))


def seconds_to_fcpxml(
    seconds: float,
    rate: MediaRate | int | float | None = None,
    *,
    fps: int | float | None = None,
) -> str:
    """
    Convert seconds to an FCPXML rational time aligned to a frame rate.

    `rate` may be a MediaRate, an integer/float fps, or omitted (30).
    `fps=` is accepted as a legacy alias for `rate`.
    """
    media_rate = _coerce_rate(rate if rate is not None else fps)
    return frames_to_fcpxml_time(seconds_to_frames(seconds, media_rate), media_rate)


def _coerce_rate(rate: MediaRate | int | float | Fraction | None) -> MediaRate:
    if rate is None:
        return MediaRate.from_fraction(DEFAULT_RATE)
    if isinstance(rate, MediaRate):
        return rate
    if isinstance(rate, Fraction):
        return MediaRate.from_fraction(rate)
    if isinstance(rate, int):
        return MediaRate(rate, 1)
    return snap_rate(float(rate))


def parse_fcpxml_time(value: str) -> float:
    """Parse an FCPXML time string into seconds (for tests)."""
    value = (value or "").strip()
    if not value.endswith("s"):
        raise ValueError(f"Not an FCPXML time: {value!r}")
    body = value[:-1]
    if "/" in body:
        num, den = body.split("/", 1)
        return float(num) / float(den)
    return float(body)


def parse_fcpxml_time_fraction(value: str) -> Fraction:
    value = (value or "").strip()
    if not value.endswith("s"):
        raise ValueError(f"Not an FCPXML time: {value!r}")
    body = value[:-1]
    if "/" in body:
        num, den = body.split("/", 1)
        return Fraction(int(num), int(den))
    return Fraction(body)


def parse_timecode(tc: str, rate: MediaRate) -> tuple[int, bool]:
    """
    Parse SMPTE timecode into a 0-based frame index and drop-frame flag.

    Accepts HH:MM:SS:FF (NDF) and HH:MM:SS;FF (DF). Drop-frame math follows
    SMPTE ST 12-1 for 29.97 (drop 2) and 59.94 (drop 4).
    """
    m = _TC_RE.match((tc or "").strip())
    if not m:
        raise ValueError(f"Bad timecode: {tc!r}")
    h = int(m.group("h"))
    mi = int(m.group("m"))
    s = int(m.group("s"))
    frames = int(m.group("f"))
    drop = m.group("sep") == ";"
    base = rate.tc_base
    if base <= 0:
        raise ValueError(f"Bad timecode base for rate {rate}")
    if frames >= base or mi >= 60 or s >= 60:
        raise ValueError(f"Timecode fields out of range: {tc!r}")

    nominal = ((h * 3600) + (mi * 60) + s) * base + frames
    if not drop:
        return nominal, False
    if base not in (30, 60):
        # Semicolon on a non-DF rate: treat as NDF count.
        return nominal, False
    drop_per_min = 2 if base == 30 else 4
    total_minutes = h * 60 + mi
    skipped = drop_per_min * (total_minutes - total_minutes // 10)
    return nominal - skipped, True


def extract_timecode_from_ffprobe(data: dict) -> str | None:
    """Pick the best embedded timecode string from ffprobe JSON."""
    def from_tags(tags: dict | None) -> str | None:
        if not isinstance(tags, dict):
            return None
        for key in ("timecode", "TIMECODE", "timecode_rate"):
            raw = tags.get(key)
            if isinstance(raw, str) and _TC_RE.match(raw.strip()):
                return raw.strip()
        return None

    fmt = data.get("format") or {}
    streams = list(data.get("streams") or [])

    # Prefer video-stream tag, then tmcd data stream, then container.
    for s in streams:
        if s.get("codec_type") == "video":
            tc = from_tags(s.get("tags"))
            if tc:
                return tc
    for s in streams:
        if s.get("codec_type") == "data" or (s.get("codec_tag_string") or "").lower() == "tmcd":
            tc = from_tags(s.get("tags"))
            if tc:
                return tc
    return from_tags(fmt.get("tags"))


def media_info_from_ffprobe(data: dict) -> dict:
    """Normalize ffprobe JSON into the fields build_fcpxml / make_timelines use."""
    info = {
        "duration": None,
        "width": None,
        "height": None,
        "fps": None,
        "fps_num": None,
        "fps_den": None,
        "rate": None,  # MediaRate when known
        "timecode": None,
        "tc_frames": 0,
        "tc_drop": False,
        "has_audio": False,
        "has_video": False,
    }
    fmt = data.get("format") or {}
    try:
        info["duration"] = float(fmt.get("duration"))
    except (TypeError, ValueError):
        pass

    rate: MediaRate | None = None
    for s in data.get("streams") or []:
        ctype = s.get("codec_type")
        if ctype == "video" and not info["has_video"]:
            info["has_video"] = True
            try:
                info["width"] = int(s.get("width") or 0) or None
                info["height"] = int(s.get("height") or 0) or None
            except (TypeError, ValueError):
                pass
            # Prefer r_frame_rate (nominal) over avg_frame_rate (VFR-smoothed).
            rate = (
                MediaRate.from_ffprobe_rate(s.get("r_frame_rate"))
                or MediaRate.from_ffprobe_rate(s.get("avg_frame_rate"))
            )
        elif ctype == "audio":
            info["has_audio"] = True

    if rate is None:
        # Rare: rate only in format tags.
        rate = MediaRate.from_ffprobe_rate((fmt.get("tags") or {}).get("framerate"))

    if rate is not None:
        info["rate"] = rate
        info["fps"] = rate.fps
        info["fps_num"] = rate.num
        info["fps_den"] = rate.den

    tc = extract_timecode_from_ffprobe(data)
    if tc and rate is not None:
        try:
            frames, drop = parse_timecode(tc, rate)
            info["timecode"] = tc
            info["tc_frames"] = frames
            info["tc_drop"] = drop
        except ValueError:
            info["timecode"] = tc
    elif tc:
        info["timecode"] = tc

    return info


def file_url(path: str) -> str:
    """Absolute file:// URL with percent-encoded path segments."""
    abs_path = os.path.abspath(path)
    if os.name == "nt":
        abs_path = abs_path.replace("\\", "/")
        if not abs_path.startswith("/"):
            abs_path = "/" + abs_path
    parts = abs_path.split("/")
    encoded = "/".join(quote(p, safe="") if p else "" for p in parts)
    return "file://" + encoded


def _find_ffprobe():
    import shutil
    p = shutil.which("ffprobe")
    if p:
        return p
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        cand = os.path.join(d, "ffprobe")
        if os.path.exists(cand):
            return cand
    return None


def probe_media(path: str, *, _ffprobe_json: dict | None = None) -> dict:
    """
    Best-effort ffprobe for duration / size / rate / start timecode.

    Pass `_ffprobe_json` in tests to skip the subprocess.
    """
    empty = {
        "duration": None,
        "width": None,
        "height": None,
        "fps": None,
        "fps_num": None,
        "fps_den": None,
        "rate": None,
        "timecode": None,
        "tc_frames": 0,
        "tc_drop": False,
        "has_audio": False,
        "has_video": False,
    }
    if _ffprobe_json is not None:
        return media_info_from_ffprobe(_ffprobe_json)

    import subprocess

    ffprobe = _find_ffprobe()
    if not ffprobe or not os.path.isfile(path):
        return empty

    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            return empty
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        return empty

    return media_info_from_ffprobe(data)


def clip_media_rate(clip: dict) -> MediaRate:
    """Resolve a clip's MediaRate from probe fields or legacy fps."""
    if isinstance(clip.get("rate"), MediaRate):
        return clip["rate"]
    num, den = clip.get("fps_num"), clip.get("fps_den")
    if num and den:
        try:
            return MediaRate(int(num), int(den))
        except (TypeError, ValueError):
            pass
    if clip.get("fps"):
        return snap_rate(float(clip["fps"]))
    return MediaRate.from_fraction(DEFAULT_RATE)


def choose_timeline_rate(clips: list[dict]) -> MediaRate:
    """
    Pick a sequence frame rate from source clips.

    Prefer the most common exact rate. When sources are 29.97, the timeline
    is 29.97 (not 30). Mixed rates keep the plurality; ties prefer the first clip.
    """
    if not clips:
        return MediaRate.from_fraction(DEFAULT_RATE)
    rates = [clip_media_rate(c) for c in clips]
    counts = Counter((r.num, r.den) for r in rates)
    best_key, best_count = counts.most_common(1)[0]
    # Tie-break: first clip's rate if it shares the top count.
    first_key = (rates[0].num, rates[0].den)
    if counts[first_key] == best_count:
        return rates[0]
    return MediaRate(best_key[0], best_key[1])


def apply_timeline_timing(clips: list[dict], timeline_rate: MediaRate | None = None) -> MediaRate:
    """
    Quantize each clip's timeline placement onto integer frames.

    Mutates clips in place: sets timeline_start (seconds) and timeline_duration
    from a running frame offset so consecutive clips neither gap nor overlap by
    one frame due to independent float rounding. Returns the timeline rate used.
    """
    rate = timeline_rate or choose_timeline_rate(clips)
    offset_frames = 0
    for clip in clips:
        src_rate = clip_media_rate(clip)
        cin = float(clip.get("in") or 0.0)
        cout = float(clip.get("out") or cin)
        src_in_f = seconds_to_frames(cin, src_rate)
        src_out_f = seconds_to_frames(cout, src_rate)
        src_dur_f = max(0, src_out_f - src_in_f)
        # Wall-clock duration of the source range → timeline frames.
        if src_dur_f <= 0:
            tl_dur_f = 0
        else:
            wall = Fraction(src_dur_f) * src_rate.frame_duration
            tl_dur_f = max(1, int(round(wall * rate.fraction)))
        clip["timeline_start"] = float(Fraction(offset_frames) * rate.frame_duration)
        clip["timeline_duration"] = float(Fraction(tl_dur_f) * rate.frame_duration)
        clip["_src_in_frames"] = src_in_f
        clip["_src_dur_frames"] = src_dur_f
        clip["_tl_dur_frames"] = tl_dur_f
        clip["_tl_offset_frames"] = offset_frames
        offset_frames += tl_dur_f
    return rate


def build_fcpxml(
    *,
    project_name: str,
    aspect: str,
    clips: list[dict],
    event_name: str | None = None,
    timeline_rate: MediaRate | None = None,
) -> str:
    """
    Build an FCPXML 1.9 document string.

    Each item in clips:
      filename, path, in, out, duration (source media duration, optional),
      width/height/has_audio/has_video (optional),
      fps_num/fps_den or fps or rate (optional),
      timecode / tc_frames / tc_drop (optional; from probe_media)
    """
    size = ASPECT_SIZE.get(aspect) or ASPECT_SIZE["16:9"]
    event_name = event_name or project_name
    tl_rate = apply_timeline_timing(clips, timeline_rate)

    fcpxml = ET.Element("fcpxml", version="1.9")
    resources = ET.SubElement(fcpxml, "resources")

    format_id = "r1"
    vertical = size["height"] > size["width"]
    ET.SubElement(
        resources,
        "format",
        id=format_id,
        name=tl_rate.format_name(size["width"], size["height"], vertical=vertical),
        frameDuration=tl_rate.frame_duration_attr(),
        width=str(size["width"]),
        height=str(size["height"]),
        colorSpace="1-1-1 (Rec. 709)",
    )

    asset_ids = []
    next_id = 2
    for i, clip in enumerate(clips):
        asset_id = f"r{next_id}"
        next_id += 1
        asset_ids.append(asset_id)
        src = file_url(clip["path"])
        src_rate = clip_media_rate(clip)

        src_dur = clip.get("duration")
        if src_dur is None:
            src_dur = max(float(clip.get("out") or 0), float(clip.get("in") or 0) + 0.1)
        src_dur_frames = max(
            seconds_to_frames(float(src_dur), src_rate),
            int(clip.get("_src_in_frames") or 0) + int(clip.get("_src_dur_frames") or 0),
            1,
        )

        has_video = "1" if clip.get("has_video", True) else "0"
        has_audio = "1" if clip.get("has_audio", True) else "0"

        w = int(clip["width"]) if clip.get("width") else size["width"]
        h = int(clip["height"]) if clip.get("height") else size["height"]
        # Per-asset format when rate or geometry differs from the sequence.
        needs_own_fmt = (
            (src_rate.num, src_rate.den) != (tl_rate.num, tl_rate.den)
            or (w, h) != (size["width"], size["height"])
        )
        if needs_own_fmt:
            clip_fmt = f"r{next_id}"
            next_id += 1
            ET.SubElement(
                resources,
                "format",
                id=clip_fmt,
                name=src_rate.format_name(w, h, vertical=h > w),
                frameDuration=src_rate.frame_duration_attr(),
                width=str(w),
                height=str(h),
            )
        else:
            clip_fmt = format_id

        tc_frames = int(clip.get("tc_frames") or 0)
        if not tc_frames and clip.get("timecode"):
            try:
                tc_frames, drop = parse_timecode(str(clip["timecode"]), src_rate)
                clip["tc_drop"] = bool(clip.get("tc_drop")) or drop
            except ValueError:
                tc_frames = 0
        tc_drop = bool(clip.get("tc_drop"))
        if tc_drop is False and not clip.get("timecode"):
            tc_drop = src_rate.drop_frame_default

        # FCPXML 1.9: location lives on <media-rep>, not on <asset src>.
        asset = ET.SubElement(
            resources,
            "asset",
            id=asset_id,
            name=clip.get("filename") or os.path.basename(clip["path"]),
            start=frames_to_fcpxml_time(tc_frames, src_rate),
            duration=frames_to_fcpxml_time(src_dur_frames, src_rate),
            hasVideo=has_video,
            hasAudio=has_audio,
            format=clip_fmt,
        )
        if has_audio == "1":
            asset.set("audioSources", "1")
            asset.set("audioChannels", "2")
            asset.set("audioRate", "48000")
        ET.SubElement(asset, "media-rep", kind="original-media", src=src)

        clip["_asset_tc_frames"] = tc_frames
        clip["_asset_tc_drop"] = tc_drop
        clip["_src_rate"] = src_rate

    library = ET.SubElement(fcpxml, "library")
    event = ET.SubElement(library, "event", name=event_name)
    project = ET.SubElement(event, "project", name=project_name)

    total_frames = sum(int(c.get("_tl_dur_frames") or 0) for c in clips)
    seq_tc = "DF" if tl_rate.drop_frame_default else "NDF"
    sequence = ET.SubElement(
        project,
        "sequence",
        format=format_id,
        duration=frames_to_fcpxml_time(total_frames, tl_rate),
        tcStart="0s",
        tcFormat=seq_tc,
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(sequence, "spine")

    for i, clip in enumerate(clips):
        src_rate = clip.get("_src_rate") or clip_media_rate(clip)
        src_in_f = int(clip.get("_src_in_frames") or 0)
        tl_off_f = int(clip.get("_tl_offset_frames") or 0)
        tl_dur_f = int(clip.get("_tl_dur_frames") or 0)
        asset_tc = int(clip.get("_asset_tc_frames") or 0)
        # asset-clip/@start is absolute source timecode (asset start + in point).
        start_frames = asset_tc + src_in_f
        tc_fmt = "DF" if clip.get("_asset_tc_drop") else "NDF"
        # offset/duration use the sequence timebase; start uses the source
        # media timebase (absolute TC). Resolve conforms mixed rates.
        attrs = {
            "ref": asset_ids[i],
            "offset": frames_to_fcpxml_time(tl_off_f, tl_rate),
            "name": clip.get("filename") or os.path.basename(clip["path"]),
            "start": frames_to_fcpxml_time(start_frames, src_rate),
            "duration": frames_to_fcpxml_time(tl_dur_f, tl_rate),
            "tcFormat": tc_fmt,
        }
        ET.SubElement(spine, "asset-clip", **attrs)

    return _pretty_xml(fcpxml)


def _pretty_xml(root: ET.Element) -> str:
    rough = ET.tostring(root, encoding="utf-8")
    parsed = minidom.parseString(rough)
    body = parsed.documentElement.toprettyxml(indent="  ")
    lines = [line for line in body.splitlines() if line.strip()]
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE fcpxml>", *lines]
    return "\n".join(out) + "\n"


def validate_fcpxml_structure(xml_text: str) -> list[str]:
    """
    Lightweight structural checks (well-formed + expected FCPXML 1.9 shape).
    Returns a list of problem strings (empty = ok).
    """
    problems = []
    stripped = "\n".join(
        ln for ln in xml_text.splitlines()
        if not ln.strip().startswith("<!DOCTYPE")
    )
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as e:
        return [f"XML parse error: {e}"]

    if root.tag != "fcpxml":
        problems.append(f"root element is <{root.tag}>, expected <fcpxml>")
        return problems
    ver = root.get("version")
    if ver not in ("1.8", "1.9", "1.10"):
        problems.append(f"unexpected fcpxml version {ver!r}")

    resources = root.find("resources")
    if resources is None:
        problems.append("missing <resources>")
        return problems

    formats = {f.get("id"): f for f in resources.findall("format")}
    assets = list(resources.findall("asset"))
    if not assets:
        problems.append("no <asset> resources")

    for asset in assets:
        aid = asset.get("id")
        # Canonical FCPXML 1.9: src only on media-rep.
        if asset.get("src"):
            problems.append(
                f"asset {aid} has src= attribute; use <media-rep src> only "
                f"(FCPXML 1.9 / Resolve)"
            )
        media_rep = asset.find("media-rep")
        if media_rep is None:
            problems.append(f"asset {aid} missing <media-rep> (required for reliable Resolve import)")
        else:
            src = media_rep.get("src") or ""
            if not src.startswith("file://"):
                problems.append(f"asset {aid} media-rep src is not a file:// URL")
        fmt = asset.get("format")
        if fmt and fmt not in formats:
            problems.append(f"asset {aid} references unknown format {fmt}")
        else:
            fmt_el = formats.get(fmt) if fmt else None
            if fmt_el is not None and not fmt_el.get("frameDuration"):
                problems.append(f"format {fmt} missing frameDuration")
        for attr in ("start", "duration"):
            val = asset.get(attr)
            if val:
                try:
                    parse_fcpxml_time(val)
                except (TypeError, ValueError):
                    problems.append(f"asset {aid} has bad {attr}={val!r}")

    library = root.find("library")
    if library is None:
        problems.append("missing <library>")
        return problems
    sequence = library.find("./event/project/sequence")
    if sequence is None:
        problems.append("missing sequence under library/event/project")
        return problems
    spine = sequence.find("spine")
    if spine is None:
        problems.append("missing <spine>")
        return problems

    seq_fmt = formats.get(sequence.get("format") or "")
    try:
        if seq_fmt is not None and seq_fmt.get("frameDuration"):
            seq_fd = parse_fcpxml_time_fraction(seq_fmt.get("frameDuration"))
        else:
            seq_fd = Fraction(1, 30)
    except (TypeError, ValueError):
        seq_fd = Fraction(1, 30)
        problems.append("sequence format has bad frameDuration")

    asset_ids = {a.get("id") for a in assets}
    offset_acc = Fraction(0)
    for i, clip in enumerate(spine.findall("asset-clip")):
        ref = clip.get("ref")
        if ref not in asset_ids:
            problems.append(f"asset-clip[{i}] ref={ref!r} not in resources")
        for attr in ("offset", "start", "duration"):
            val = clip.get(attr)
            if not val:
                problems.append(f"asset-clip[{i}] missing {attr}")
                continue
            try:
                frac = parse_fcpxml_time_fraction(val)
            except (TypeError, ValueError):
                problems.append(f"asset-clip[{i}] bad {attr}={val!r}")
                continue
            if attr == "offset":
                # Exact frame alignment: no one-frame gap/overlap.
                if abs(frac - offset_acc) > (seq_fd / 2 if seq_fd > 0 else 0):
                    expected = (
                        frames_to_fcpxml_time(
                            int(round(offset_acc / seq_fd)),
                            MediaRate(seq_fd.denominator, seq_fd.numerator),
                        )
                        if seq_fd > 0
                        else "0s"
                    )
                    problems.append(
                        f"asset-clip[{i}] offset {val} does not follow previous clips "
                        f"(expected {expected})"
                    )
            if attr == "duration":
                if frac < 0:
                    problems.append(f"asset-clip[{i}] negative duration")
                offset_acc += frac

    return problems
