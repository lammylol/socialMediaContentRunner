#!/usr/bin/env python3
"""Build FCPXML 1.9 timelines that DaVinci Resolve Free can import."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from urllib.parse import quote
from xml.dom import minidom


# Timeline defaults Resolve imports reliably.
ASPECT_FORMATS = {
    "16:9": {"width": 1920, "height": 1080, "name": "FFVideoFormat1080p30"},
    "9:16": {"width": 1080, "height": 1920, "name": "FFVideoFormat1080p30Vertical"},
}
DEFAULT_FPS = 30
# frameDuration for 30 fps
FRAME_DURATION = "1/30s"
TIMEBASE = 30


def file_url(path: str) -> str:
    """Absolute file:// URL with percent-encoded path segments."""
    abs_path = os.path.abspath(path)
    if os.name == "nt":
        # file:///C:/path
        abs_path = abs_path.replace("\\", "/")
        if not abs_path.startswith("/"):
            abs_path = "/" + abs_path
    parts = abs_path.split("/")
    encoded = "/".join(quote(p, safe="") if p else "" for p in parts)
    return "file://" + encoded


def seconds_to_fcpxml(seconds: float, fps: int = DEFAULT_FPS) -> str:
    """
    Convert seconds to an FCPXML rational time aligned to the timeline frame rate.
    Uses N/fps seconds so Resolve gets clean frame boundaries.
    """
    if seconds is None:
        seconds = 0.0
    if seconds < 0:
        seconds = 0.0
    frames = int(round(float(seconds) * fps))
    if frames < 0:
        frames = 0
    if frames == 0:
        return "0s"
    return f"{frames}/{fps}s"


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


def probe_media(path: str) -> dict:
    """Best-effort ffprobe for duration / size / fps. Returns empty fields on failure."""
    info = {
        "duration": None,
        "width": None,
        "height": None,
        "fps": None,
        "has_audio": False,
        "has_video": False,
    }
    import json
    import subprocess

    ffprobe = _find_ffprobe()
    if not ffprobe or not os.path.isfile(path):
        return info

    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            return info
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        return info

    fmt = data.get("format") or {}
    try:
        info["duration"] = float(fmt.get("duration"))
    except (TypeError, ValueError):
        pass

    for s in data.get("streams") or []:
        ctype = s.get("codec_type")
        if ctype == "video" and not info["has_video"]:
            info["has_video"] = True
            try:
                info["width"] = int(s.get("width") or 0) or None
                info["height"] = int(s.get("height") or 0) or None
            except (TypeError, ValueError):
                pass
            rate = s.get("avg_frame_rate") or s.get("r_frame_rate") or ""
            if isinstance(rate, str) and "/" in rate:
                try:
                    a, b = rate.split("/", 1)
                    if float(b) != 0:
                        info["fps"] = float(a) / float(b)
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
        elif ctype == "audio":
            info["has_audio"] = True
    return info


def build_fcpxml(
    *,
    project_name: str,
    aspect: str,
    clips: list[dict],
    event_name: str | None = None,
) -> str:
    """
    Build an FCPXML 1.9 document string.

    Each item in clips:
      filename, path, in, out, duration (source media duration, optional),
      width/height/has_audio/has_video (optional)
    """
    fmt_spec = ASPECT_FORMATS.get(aspect) or ASPECT_FORMATS["16:9"]
    event_name = event_name or project_name

    fcpxml = ET.Element("fcpxml", version="1.9")
    resources = ET.SubElement(fcpxml, "resources")
    format_id = "r1"
    ET.SubElement(
        resources,
        "format",
        id=format_id,
        name=fmt_spec["name"],
        frameDuration=FRAME_DURATION,
        width=str(fmt_spec["width"]),
        height=str(fmt_spec["height"]),
        colorSpace="1-1-1 (Rec. 709)",
    )

    asset_ids = []
    for i, clip in enumerate(clips):
        asset_id = f"r{i + 2}"
        asset_ids.append(asset_id)
        src = file_url(clip["path"])
        src_dur = clip.get("duration")
        if src_dur is None:
            # Fall back to out point so the asset at least covers the used range.
            src_dur = max(float(clip.get("out") or 0), float(clip.get("in") or 0) + 0.1)
        has_video = "1" if clip.get("has_video", True) else "0"
        has_audio = "1" if clip.get("has_audio", True) else "0"
        # Per-clip format when dimensions known and differ from timeline.
        clip_fmt = format_id
        w, h = clip.get("width"), clip.get("height")
        if w and h and (int(w), int(h)) != (fmt_spec["width"], fmt_spec["height"]):
            clip_fmt = f"rfmt{i + 2}"
            ET.SubElement(
                resources,
                "format",
                id=clip_fmt,
                name=f"FFVideoFormat{w}x{h}",
                frameDuration=FRAME_DURATION,
                width=str(int(w)),
                height=str(int(h)),
            )
        asset = ET.SubElement(
            resources,
            "asset",
            id=asset_id,
            name=clip.get("filename") or os.path.basename(clip["path"]),
            src=src,
            start="0s",
            duration=seconds_to_fcpxml(src_dur),
            hasVideo=has_video,
            hasAudio=has_audio,
            format=clip_fmt,
        )
        if has_audio == "1":
            asset.set("audioSources", "1")
            asset.set("audioChannels", "2")
            asset.set("audioRate", "48000")
        ET.SubElement(asset, "media-rep", kind="original-media", src=src)

    library = ET.SubElement(fcpxml, "library")
    event = ET.SubElement(library, "event", name=event_name)
    project = ET.SubElement(event, "project", name=project_name)

    total_dur = 0.0
    for clip in clips:
        total_dur += max(0.0, float(clip["out"]) - float(clip["in"]))

    sequence = ET.SubElement(
        project,
        "sequence",
        format=format_id,
        duration=seconds_to_fcpxml(total_dur),
        tcStart="0s",
        tcFormat="NDF",
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(sequence, "spine")

    offset = 0.0
    for i, clip in enumerate(clips):
        cin = float(clip["in"])
        cout = float(clip["out"])
        dur = max(0.0, cout - cin)
        attrs = {
            "ref": asset_ids[i],
            "offset": seconds_to_fcpxml(offset),
            "name": clip.get("filename") or os.path.basename(clip["path"]),
            "start": seconds_to_fcpxml(cin),
            "duration": seconds_to_fcpxml(dur),
            "tcFormat": "NDF",
        }
        ET.SubElement(spine, "asset-clip", **attrs)
        offset += dur

    return _pretty_xml(fcpxml)


def _pretty_xml(root: ET.Element) -> str:
    rough = ET.tostring(root, encoding="utf-8")
    parsed = minidom.parseString(rough)
    # minidom adds an XML declaration; ensure UTF-8 and DOCTYPE for FCPXML.
    body = parsed.documentElement.toprettyxml(indent="  ")
    # toprettyxml on element includes the element only when called that way…
    # Actually documentElement.toprettyxml returns the element tree without declaration.
    lines = [line for line in body.splitlines() if line.strip()]
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE fcpxml>", *lines]
    return "\n".join(out) + "\n"


def validate_fcpxml_structure(xml_text: str) -> list[str]:
    """
    Lightweight structural checks (well-formed + expected FCPXML 1.9 shape).
    Returns a list of problem strings (empty = ok).
    """
    problems = []
    # ElementTree rejects DOCTYPE in some Python builds — strip for parsing.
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
        if not asset.get("src") and asset.find("media-rep") is None:
            problems.append(f"asset {aid} missing src/media-rep")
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

    asset_ids = {a.get("id") for a in assets}
    offset_acc = 0.0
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
                secs = parse_fcpxml_time(val)
            except (TypeError, ValueError):
                problems.append(f"asset-clip[{i}] bad {attr}={val!r}")
                continue
            if attr == "offset" and abs(secs - offset_acc) > 1.0 / TIMEBASE:
                problems.append(
                    f"asset-clip[{i}] offset {secs}s does not follow previous clips "
                    f"(expected ~{offset_acc}s)"
                )
            if attr == "duration":
                if secs < 0:
                    problems.append(f"asset-clip[{i}] negative duration")
                offset_acc += secs

    return problems
