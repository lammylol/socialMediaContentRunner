#!/usr/bin/env python3
"""Load and validate edit plan files (YAML or JSON)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

ALLOWED_TYPES = frozenset({"reel", "long"})
ALLOWED_ASPECTS = frozenset({"9:16", "16:9"})


class PlanError(ValueError):
    """Invalid or unreadable edit plan."""


def _require_mapping(obj: Any, where: str) -> dict:
    if not isinstance(obj, dict):
        raise PlanError(f"{where} must be a mapping/object")
    return obj


def _optional_float(value: Any, where: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as e:
        raise PlanError(f"{where} must be a number") from e


def _optional_str(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PlanError(f"{where} must be a string")
    text = value.strip()
    return text or None


def load_plan_file(path: str) -> dict:
    """Parse a plan file from disk. Supports .yaml/.yml (PyYAML) and .json."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise PlanError(f"Plan file not found: {path}")
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError as e:
                raise PlanError(
                    "Reading YAML plans requires PyYAML. "
                    "Install it (`pip install pyyaml`) or use a .json plan."
                ) from e
            data = yaml.safe_load(raw)
        elif ext == ".json":
            data = json.loads(raw)
        else:
            # Try YAML first, then JSON.
            try:
                import yaml
                data = yaml.safe_load(raw)
            except Exception:
                data = json.loads(raw)
    except PlanError:
        raise
    except Exception as e:
        raise PlanError(f"Could not parse plan {path}: {e}") from e
    return normalize_plan(data, source=path)


def normalize_plan(data: Any, source: str = "<plan>") -> dict:
    """Validate and normalize a plan dict into a stable shape."""
    root = _require_mapping(data, source)
    version = root.get("version", 1)
    if version != 1:
        raise PlanError(f"Unsupported plan version {version!r} (expected 1)")

    defaults = _require_mapping(root.get("defaults") or {}, "defaults")
    default_handle = _optional_float(defaults.get("handle_sec", 1.0), "defaults.handle_sec")
    if default_handle is None:
        default_handle = 1.0
    if default_handle < 0:
        raise PlanError("defaults.handle_sec must be >= 0")
    default_aspect = _optional_str(defaults.get("aspect"), "defaults.aspect") or "9:16"
    if default_aspect not in ALLOWED_ASPECTS:
        raise PlanError(f"defaults.aspect must be one of {sorted(ALLOWED_ASPECTS)}")

    videos_raw = root.get("videos")
    if not isinstance(videos_raw, list) or not videos_raw:
        raise PlanError("Plan must include a non-empty 'videos' list")

    videos = []
    seen_titles = set()
    for i, item in enumerate(videos_raw):
        where = f"videos[{i}]"
        v = _require_mapping(item, where)
        title = _optional_str(v.get("title"), f"{where}.title")
        if not title:
            raise PlanError(f"{where}.title is required")
        key = title.casefold()
        if key in seen_titles:
            raise PlanError(f"Duplicate video title: {title!r}")
        seen_titles.add(key)

        vtype = (_optional_str(v.get("type"), f"{where}.type") or "reel").lower()
        if vtype not in ALLOWED_TYPES:
            raise PlanError(f"{where}.type must be one of {sorted(ALLOWED_TYPES)}")

        aspect = _optional_str(v.get("aspect"), f"{where}.aspect") or default_aspect
        if aspect not in ALLOWED_ASPECTS:
            raise PlanError(f"{where}.aspect must be one of {sorted(ALLOWED_ASPECTS)}")

        target_length = _optional_float(v.get("target_length"), f"{where}.target_length")
        if target_length is not None and target_length <= 0:
            raise PlanError(f"{where}.target_length must be > 0")

        handle_sec = _optional_float(v.get("handle_sec"), f"{where}.handle_sec")
        if handle_sec is None:
            handle_sec = default_handle
        if handle_sec < 0:
            raise PlanError(f"{where}.handle_sec must be >= 0")

        captions = {}
        caps = v.get("captions")
        if caps is not None:
            caps = _require_mapping(caps, f"{where}.captions")
            for lang, text in caps.items():
                if not isinstance(lang, str) or not lang.strip():
                    raise PlanError(f"{where}.captions keys must be language codes")
                if text is None:
                    continue
                if not isinstance(text, str):
                    raise PlanError(f"{where}.captions.{lang} must be a string")
                captions[lang.strip().lower()] = text.strip()

        clips_raw = v.get("clips")
        if not isinstance(clips_raw, list) or not clips_raw:
            raise PlanError(f"{where}.clips must be a non-empty list")

        clips = []
        for j, citem in enumerate(clips_raw):
            cwhere = f"{where}.clips[{j}]"
            c = _require_mapping(citem, cwhere)
            filename = _optional_str(c.get("filename"), f"{cwhere}.filename")
            if not filename:
                raise PlanError(f"{cwhere}.filename is required")
            cin = _optional_float(c.get("in"), f"{cwhere}.in")
            cout = _optional_float(c.get("out"), f"{cwhere}.out")
            if cin is not None and cin < 0:
                raise PlanError(f"{cwhere}.in must be >= 0")
            if cout is not None and cout < 0:
                raise PlanError(f"{cwhere}.out must be >= 0")
            if cin is not None and cout is not None and cout <= cin:
                raise PlanError(f"{cwhere}: out must be greater than in")
            clips.append({
                "filename": filename,
                "in": cin,
                "out": cout,
                "moment": _optional_str(c.get("moment"), f"{cwhere}.moment"),
                "notes": _optional_str(c.get("notes"), f"{cwhere}.notes"),
            })

        videos.append({
            "title": title,
            "type": vtype,
            "aspect": aspect,
            "target_length": target_length,
            "handle_sec": handle_sec,
            "captions": captions,
            "clips": clips,
        })

    return {
        "version": 1,
        "source": source,
        "defaults": {"handle_sec": default_handle, "aspect": default_aspect},
        "videos": videos,
    }


def find_video(plan: dict, title: str) -> dict | None:
    want = title.casefold().strip()
    for v in plan["videos"]:
        if v["title"].casefold() == want:
            return v
    return None


def slugify_title(title: str) -> str:
    """Filesystem-safe slug for output folders."""
    s = re.sub(r"[^\w\s\-]+", "", title, flags=re.UNICODE)
    s = re.sub(r"[\s\-]+", "_", s.strip())
    return (s or "video")[:120]
