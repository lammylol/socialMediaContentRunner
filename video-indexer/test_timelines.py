#!/usr/bin/env python3
"""Tests for edit plans, rough trim, FCPXML/SRT export (fake fixtures only)."""

import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from edit_plan import PlanError, load_plan_file, normalize_plan, slugify_title  # noqa: E402
from fcpxml_export import (  # noqa: E402
    MediaRate,
    apply_timeline_timing,
    build_fcpxml,
    choose_timeline_rate,
    file_url,
    frames_to_fcpxml_time,
    media_info_from_ffprobe,
    parse_fcpxml_time,
    parse_timecode,
    probe_media,
    seconds_to_fcpxml,
    validate_fcpxml_structure,
)
from rough_trim import (  # noqa: E402
    allocate_budgets,
    best_segment_for_moment,
    resolve_clip_trim,
)
from srt_export import (  # noqa: E402
    captions_to_timeline_cues,
    cues_to_srt,
    format_srt_timestamp,
    parse_srt_timestamp,
    segments_to_timeline_cues,
)
import make_timelines as mt  # noqa: E402
from index_videos import normalize_whisper_segments, needs_segment_backfill  # noqa: E402


EXAMPLE_PLAN = ROOT / "plans" / "example.yaml"

FAKE_INDEX = [
    {
        "filename": "CLIP_A_harbor.mp4",
        "path": "/path/to/clips/CLIP_A_harbor.mp4",
        "duration": 20.0,
        "transcript": "You can hear the waves against the pier this morning.",
        "segments": [
            {"start": 2.0, "end": 5.5, "text": "You can hear the waves against the pier"},
            {"start": 6.0, "end": 9.0, "text": "this morning."},
        ],
        "frame_notes": [{"time": 4.0, "note": "water hitting wooden pilings"}],
    },
    {
        "filename": "CLIP_B_walk.mp4",
        "path": "/path/to/clips/CLIP_B_walk.mp4",
        "duration": 15.0,
        "transcript": "Walking along quietly.",
        "segments": [
            {"start": 0.5, "end": 3.0, "text": "Walking along quietly."},
        ],
        "frame_notes": [],
    },
    {
        "filename": "CLIP_C_hello.mp4",
        "path": "/path/to/clips/CLIP_C_hello.mp4",
        "duration": 12.0,
        "transcript": "Just saying good morning to everyone here.",
        "segments": [
            {"start": 1.0, "end": 4.5, "text": "Just saying good morning to everyone here."},
        ],
        "frame_notes": [{"time": 2.0, "note": "person facing camera smiling"}],
    },
    {
        "filename": "CLIP_D_market.mp4",
        "path": "/path/to/clips/CLIP_D_market.mp4",
        "duration": 30.0,
        "transcript": "Look at that fruit stall over there.",
        "segments": [
            {"start": 8.0, "end": 12.0, "text": "Look at that fruit stall over there."},
        ],
        "frame_notes": [],
    },
    {
        "filename": "CLIP_E_crowd.mp4",
        "path": "/path/to/clips/CLIP_E_crowd.mp4",
        "duration": 25.0,
        "transcript": "",
        "segments": [],
        "frame_notes": [{"time": 10.0, "note": "busy square with tents"}],
    },
]


class TestEditPlan(unittest.TestCase):
    def test_example_plan_loads(self):
        plan = load_plan_file(str(EXAMPLE_PLAN))
        self.assertEqual(plan["version"], 1)
        self.assertEqual(len(plan["videos"]), 2)
        self.assertEqual(plan["videos"][0]["title"], "Harbor Morning Reel")
        self.assertEqual(plan["videos"][0]["aspect"], "9:16")
        self.assertEqual(len(plan["videos"][0]["clips"]), 3)

    def test_rejects_bad_times(self):
        with self.assertRaises(PlanError):
            normalize_plan({
                "version": 1,
                "videos": [{
                    "title": "Bad",
                    "clips": [{"filename": "a.mp4", "in": 5, "out": 2}],
                }],
            })

    def test_slugify(self):
        self.assertEqual(slugify_title("Harbor Morning Reel"), "Harbor_Morning_Reel")


class TestRoughTrim(unittest.TestCase):
    def test_explicit_trim(self):
        trim = resolve_clip_trim(
            {"filename": "x.mp4", "in": 1.5, "out": 8.0, "moment": None},
            FAKE_INDEX[1],
            handle_sec=1.0,
        )
        self.assertEqual(trim["method"], "explicit")
        self.assertAlmostEqual(trim["in"], 1.5)
        self.assertAlmostEqual(trim["out"], 8.0)

    def test_moment_uses_segments(self):
        trim = resolve_clip_trim(
            {"filename": "x.mp4", "in": None, "out": None, "moment": "waves against the pier"},
            FAKE_INDEX[0],
            handle_sec=1.0,
        )
        self.assertEqual(trim["method"], "moment_segment")
        self.assertLessEqual(trim["in"], 2.0)
        self.assertGreaterEqual(trim["out"], 5.5)
        self.assertIn("waves", (trim["matched_text"] or "").lower())

    def test_moment_falls_back_to_frame_notes(self):
        rec = {
            "filename": "old.mp4",
            "duration": 20.0,
            "transcript": "something vague",
            "segments": [],  # old index row
            "frame_notes": [{"time": 7.0, "note": "fruit stall close-up"}],
        }
        trim = resolve_clip_trim(
            {"filename": "old.mp4", "in": None, "out": None, "moment": "fruit stall"},
            rec,
            handle_sec=1.0,
        )
        self.assertEqual(trim["method"], "moment_frame_note")
        self.assertLess(trim["in"], 7.0)
        self.assertGreater(trim["out"], 7.0)

    def test_budget_allocation(self):
        clips = [
            {"in": 1.0, "out": 5.0},
            {"in": None, "out": None},
            {"in": None, "out": None},
        ]
        budgets = allocate_budgets(clips, 20.0)
        self.assertAlmostEqual(budgets[0], 4.0)
        self.assertAlmostEqual(budgets[1], 8.0)
        self.assertAlmostEqual(budgets[2], 8.0)

    def test_best_segment(self):
        seg = best_segment_for_moment(FAKE_INDEX[0]["segments"], "waves against the pier")
        self.assertIsNotNone(seg)
        self.assertAlmostEqual(seg["start"], 2.0)


# Synthetic ffprobe payload matching DJI-style 29.97 DF camera MP4s.
FAKE_FFPROBE_DJI_2997 = {
    "streams": [
        {
            "codec_type": "video",
            "width": 1920,
            "height": 1080,
            "r_frame_rate": "30000/1001",
            "avg_frame_rate": "30000/1001",
            "tags": {"timecode": "04:04:44;12"},
        },
        {
            "codec_type": "data",
            "codec_tag_string": "tmcd",
            "tags": {"timecode": "04:04:44;12"},
        },
        {"codec_type": "audio", "sample_rate": "48000"},
    ],
    "format": {
        "duration": "104.604000",
        "tags": {"timecode": "04:04:44;12"},
    },
}


class TestFCPXML(unittest.TestCase):
    def test_rational_times(self):
        self.assertEqual(seconds_to_fcpxml(0), "0s")
        self.assertEqual(seconds_to_fcpxml(1.0, fps=30), "1s")
        self.assertAlmostEqual(parse_fcpxml_time("30/30s"), 1.0)
        self.assertAlmostEqual(parse_fcpxml_time("5s"), 5.0)
        rate = MediaRate(30000, 1001)
        self.assertEqual(rate.frame_duration_attr(), "1001/30000s")
        self.assertEqual(frames_to_fcpxml_time(1, rate), "1001/30000s")

    def test_file_url_encodes_spaces(self):
        url = file_url("/path/to/my clips/a file.mp4")
        self.assertTrue(url.startswith("file://"))
        self.assertIn("my%20clips", url)
        self.assertIn("a%20file.mp4", url)
        self.assertNotRegex(url, r"/Users/")
        # Spaces in intermediate segments stay percent-encoded for Resolve file:// URLs.
        spaced = file_url("/path/to/Media Drive/clips/a.mp4")
        self.assertIn("Media%20Drive", spaced)
        self.assertNotIn("Media Drive", spaced)

    def test_build_and_validate_order(self):
        clips = [
            {
                "filename": "CLIP_A_harbor.mp4",
                "path": "/path/to/clips/CLIP_A_harbor.mp4",
                "in": 1.0,
                "out": 4.0,
                "duration": 20.0,
                "has_audio": True,
                "has_video": True,
            },
            {
                "filename": "CLIP_B_walk.mp4",
                "path": "/path/to/clips/CLIP_B_walk.mp4",
                "in": 1.5,
                "out": 8.0,
                "duration": 15.0,
                "has_audio": True,
                "has_video": True,
            },
        ]
        xml_text = build_fcpxml(
            project_name="Harbor Morning Reel",
            aspect="9:16",
            clips=clips,
        )
        self.assertIn('version="1.9"', xml_text)
        self.assertIn("<!DOCTYPE fcpxml>", xml_text)
        self.assertIn("media-rep", xml_text)
        problems = validate_fcpxml_structure(xml_text)
        self.assertEqual(problems, [], msg=problems)

        stripped = "\n".join(
            ln for ln in xml_text.splitlines() if not ln.strip().startswith("<!DOCTYPE")
        )
        root = ET.fromstring(stripped)
        fmt = root.find("./resources/format")
        self.assertEqual(fmt.get("width"), "1080")
        self.assertEqual(fmt.get("height"), "1920")
        # Default unprobed clips stay at 30 fps.
        self.assertEqual(fmt.get("frameDuration"), "1/30s")
        assets = list(root.findall("./resources/asset"))
        for asset in assets:
            self.assertIsNone(asset.get("src"))
            self.assertIsNotNone(asset.find("media-rep"))
        spine = root.find("./library/event/project/sequence/spine")
        asset_clips = list(spine.findall("asset-clip"))
        self.assertEqual(len(asset_clips), 2)
        self.assertEqual(asset_clips[0].get("name"), "CLIP_A_harbor.mp4")
        self.assertAlmostEqual(parse_fcpxml_time(asset_clips[0].get("offset")), 0.0)
        self.assertAlmostEqual(parse_fcpxml_time(asset_clips[0].get("duration")), 3.0)
        self.assertAlmostEqual(parse_fcpxml_time(asset_clips[1].get("offset")), 3.0)
        self.assertAlmostEqual(parse_fcpxml_time(asset_clips[1].get("start")), 1.5)
        self.assertAlmostEqual(parse_fcpxml_time(asset_clips[1].get("duration")), 6.5)

    def test_drop_frame_timecode_and_2997_rate(self):
        rate = MediaRate(30000, 1001)
        frames, drop = parse_timecode("04:04:44;12", rate)
        self.assertTrue(drop)
        # SMPTE DF: nominal - 2*(minutes - minutes/10)
        nominal = ((4 * 3600) + (4 * 60) + 44) * 30 + 12
        skipped = 2 * ((4 * 60 + 4) - (4 * 60 + 4) // 10)
        self.assertEqual(frames, nominal - skipped)

        info = media_info_from_ffprobe(FAKE_FFPROBE_DJI_2997)
        self.assertEqual(info["fps_num"], 30000)
        self.assertEqual(info["fps_den"], 1001)
        self.assertEqual(info["timecode"], "04:04:44;12")
        self.assertTrue(info["tc_drop"])
        self.assertEqual(info["tc_frames"], frames)

        # probe_media accepts injected JSON (no real media file).
        probed = probe_media("/path/to/clips/DJI_0001.mp4", _ffprobe_json=FAKE_FFPROBE_DJI_2997)
        self.assertEqual(probed["tc_frames"], frames)

        clips = [
            {
                "filename": "DJI_0001.mp4",
                "path": "/path/to/clips/DJI_0001.mp4",
                "in": 1.0,
                "out": 4.0,
                "duration": 104.604,
                "width": 1920,
                "height": 1080,
                "has_audio": True,
                "has_video": True,
                "fps_num": 30000,
                "fps_den": 1001,
                "timecode": "04:04:44;12",
                "tc_frames": frames,
                "tc_drop": True,
            },
            {
                "filename": "DJI_0002.mp4",
                "path": "/path/to/clips/DJI_0002.mp4",
                "in": 0.0,
                "out": 2.002,  # exactly 60 frames at 29.97
                "duration": 20.0,
                "width": 1920,
                "height": 1080,
                "has_audio": True,
                "has_video": True,
                "fps_num": 30000,
                "fps_den": 1001,
                "timecode": "04:10:00;00",
                "tc_frames": parse_timecode("04:10:00;00", rate)[0],
                "tc_drop": True,
            },
        ]
        xml_text = build_fcpxml(
            project_name="DJI Assembly",
            aspect="16:9",
            clips=clips,
        )
        problems = validate_fcpxml_structure(xml_text)
        self.assertEqual(problems, [], msg=problems)

        stripped = "\n".join(
            ln for ln in xml_text.splitlines() if not ln.strip().startswith("<!DOCTYPE")
        )
        root = ET.fromstring(stripped)
        fmt = root.find("./resources/format")
        self.assertEqual(fmt.get("frameDuration"), "1001/30000s")
        sequence = root.find("./library/event/project/sequence")
        self.assertEqual(sequence.get("tcFormat"), "DF")

        assets = list(root.findall("./resources/asset"))
        self.assertEqual(len(assets), 2)
        self.assertIsNone(assets[0].get("src"))
        self.assertEqual(
            assets[0].get("start"),
            frames_to_fcpxml_time(frames, rate),
        )
        media_rep = assets[0].find("media-rep")
        self.assertEqual(media_rep.get("kind"), "original-media")
        self.assertTrue(media_rep.get("src", "").startswith("file://"))

        spine = list(root.find("./library/event/project/sequence/spine").findall("asset-clip"))
        # asset-clip start = asset TC + in-point (1s ≈ 30 frames at 29.97).
        in_frames = 30  # round(1.0 * 30000/1001)
        expected_start = frames_to_fcpxml_time(frames + in_frames, rate)
        self.assertEqual(spine[0].get("start"), expected_start)
        self.assertEqual(spine[0].get("tcFormat"), "DF")
        # Second clip offset equals first duration — no gap/overlap.
        self.assertEqual(spine[1].get("offset"), spine[0].get("duration"))

    def test_no_one_frame_gap_from_float_rounding(self):
        # Values that used to drift when offset/duration were rounded independently.
        clips = [
            {
                "filename": f"CLIP_{i}.mp4",
                "path": f"/path/to/clips/CLIP_{i}.mp4",
                "in": 0.0,
                "out": 1.0 / 3.0,  # 10 frames at 30fps after round? 0.333…→10
                "duration": 10.0,
                "has_audio": True,
                "has_video": True,
                "fps_num": 30,
                "fps_den": 1,
            }
            for i in range(6)
        ]
        rate = choose_timeline_rate(clips)
        apply_timeline_timing(clips, rate)
        xml_text = build_fcpxml(project_name="Gap Check", aspect="16:9", clips=clips)
        self.assertEqual(validate_fcpxml_structure(xml_text), [])
        stripped = "\n".join(
            ln for ln in xml_text.splitlines() if not ln.strip().startswith("<!DOCTYPE")
        )
        root = ET.fromstring(stripped)
        spine = list(root.find("./library/event/project/sequence/spine").findall("asset-clip"))
        cursor = 0.0
        for clip in spine:
            self.assertAlmostEqual(parse_fcpxml_time(clip.get("offset")), cursor, places=6)
            cursor += parse_fcpxml_time(clip.get("duration"))

    def test_example_plan_generates_valid_fcpxml(self):
        plan = load_plan_file(str(EXAMPLE_PLAN))
        index = {r["filename"]: r for r in FAKE_INDEX}
        index.update({r["filename"].lower(): r for r in FAKE_INDEX})
        video = plan["videos"][0]
        result = mt.build_video_timeline(video, index, translate_ko=False)
        self.assertTrue(result["struct_ok"], msg=result["warnings"])
        self.assertIn("CLIP_A_harbor.mp4", result["fcpxml"])
        self.assertTrue(result["en_srt"])
        # Media is missing on this Linux test host — warnings expected, not crashes.
        self.assertTrue(any("media missing" in w or "unknown filename" in w for w in result["warnings"])
                        or any(not c["media_ok"] for c in result["clips"]))


class TestSRT(unittest.TestCase):
    def test_timestamps(self):
        self.assertEqual(format_srt_timestamp(0), "00:00:00,000")
        self.assertEqual(format_srt_timestamp(3661.5), "01:01:01,500")
        self.assertAlmostEqual(parse_srt_timestamp("01:01:01,500"), 3661.5)

    def test_cues_roundtrip(self):
        cues = [
            {"start": 0.0, "end": 2.0, "text": "Hello there"},
            {"start": 2.0, "end": 5.5, "text": "Second line"},
        ]
        text = cues_to_srt(cues)
        self.assertIn("1\n00:00:00,000 --> 00:00:02,000\nHello there", text)
        self.assertIn("2\n00:00:02,000 --> 00:00:05,500\nSecond line", text)

    def test_segments_mapped_to_timeline(self):
        clips = [{
            "timeline_start": 10.0,
            "in": 2.0,
            "out": 6.0,
            "segments": [
                {"start": 1.0, "end": 3.0, "text": "partial"},
                {"start": 3.5, "end": 5.0, "text": "inside"},
                {"start": 7.0, "end": 9.0, "text": "outside"},
            ],
        }]
        cues = segments_to_timeline_cues(clips)
        texts = [c["text"] for c in cues]
        self.assertIn("partial", texts)
        self.assertIn("inside", texts)
        self.assertNotIn("outside", texts)
        inside = next(c for c in cues if c["text"] == "inside")
        self.assertAlmostEqual(inside["start"], 10.0 + (3.5 - 2.0))

    def test_plan_captions_spread(self):
        cues = captions_to_timeline_cues("Line one.\n\nLine two.", 10.0)
        self.assertEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0]["start"], 0.0)
        self.assertAlmostEqual(cues[1]["end"], 10.0)


class TestSegmentsHelpers(unittest.TestCase):
    def test_normalize_whisper_segments(self):
        raw = [
            {"start": 0.0, "end": 1.0, "text": " hi ", "no_speech_prob": 0.1, "avg_logprob": -0.2},
            {"start": 1.0, "end": 2.0, "text": "noise", "no_speech_prob": 0.9, "avg_logprob": -1.5},
            {"start": 2.0, "end": 3.0, "text": "", "no_speech_prob": 0.1, "avg_logprob": -0.2},
        ]
        kept = normalize_whisper_segments(raw)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["text"], "hi")
        self.assertEqual(kept[0]["start"], 0.0)

    def test_needs_backfill(self):
        self.assertTrue(needs_segment_backfill({"transcript": "hello", "segments": []}))
        self.assertTrue(needs_segment_backfill({"transcript": "hello"}))
        self.assertFalse(needs_segment_backfill({
            "transcript": "hello",
            "segments": [{"start": 0, "end": 1, "text": "hello"}],
        }))
        # Empty transcript + empty segments: nothing useful to backfill from speech.
        self.assertFalse(needs_segment_backfill({"transcript": "", "segments": []}))


class TestExportDryRun(unittest.TestCase):
    def test_writes_files_with_fake_index(self):
        plan = load_plan_file(str(EXAMPLE_PLAN))
        index = {r["filename"]: r for r in FAKE_INDEX}
        index.update({r["filename"].lower(): r for r in FAKE_INDEX})
        with tempfile.TemporaryDirectory() as tmp:
            # Point missing media at temp placeholders so "media missing" is controlled.
            for name in list(index):
                if name != index[name].get("filename"):
                    continue
                rec = dict(index[name])
                fake = os.path.join(tmp, "media", rec["filename"])
                os.makedirs(os.path.dirname(fake), exist_ok=True)
                with open(fake, "wb") as f:
                    f.write(b"not a real video")
                rec["path"] = fake
                index[name] = rec
                index[name.lower()] = rec

            result = mt.build_video_timeline(plan["videos"][0], index)
            out_dir = mt.export_video(result, tmp, make_bin=True, preview=False)
            slug = slugify_title(plan["videos"][0]["title"])
            self.assertTrue(os.path.isfile(os.path.join(out_dir, f"{slug}.fcpxml")))
            self.assertTrue(os.path.isfile(os.path.join(out_dir, f"{slug}.en.srt")))
            self.assertTrue(os.path.isfile(os.path.join(out_dir, f"{slug}.meta.json")))
            # Symlinks created under media/
            self.assertTrue(os.path.islink(os.path.join(out_dir, "media", "CLIP_A_harbor.mp4")))
            with open(os.path.join(out_dir, f"{slug}.fcpxml"), encoding="utf-8") as f:
                xml_text = f.read()
            self.assertEqual(validate_fcpxml_structure(xml_text), [])


class TestMissingClipsWarn(unittest.TestCase):
    def test_unknown_filename_warns(self):
        video = {
            "title": "Test",
            "type": "reel",
            "aspect": "9:16",
            "target_length": 20,
            "handle_sec": 1.0,
            "captions": {},
            "clips": [{"filename": "DOES_NOT_EXIST.mp4", "in": None, "out": None, "moment": None, "notes": None}],
        }
        result = mt.build_video_timeline(video, {})
        self.assertTrue(any("unknown filename" in w for w in result["warnings"]))
        self.assertEqual(len(result["clips"]), 1)


if __name__ == "__main__":
    unittest.main()
