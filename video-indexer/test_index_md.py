#!/usr/bin/env python3
"""Tests for timestamped Markdown rendering and --rebuild-md (fake fixtures only)."""

import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def _load():
    spec = importlib.util.spec_from_file_location(
        "index_videos", os.path.join(HERE, "index_videos.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestIndexMd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_fmt_duration_mss_and_hmmss(self):
        self.assertEqual(self.mod.fmt_duration(12), "0:12")
        self.assertEqual(self.mod.fmt_duration(75), "1:15")
        self.assertEqual(self.mod.fmt_duration(3661), "1:01:01")

    def test_merge_short_adjacent_segments(self):
        segs = [
            {"start": 0.0, "end": 0.4, "text": "we're"},
            {"start": 0.45, "end": 0.9, "text": "moving"},
            {"start": 3.0, "end": 5.0, "text": "later line"},
        ]
        merged = self.mod.merge_segments_for_md(segs)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["text"], "we're moving")
        self.assertAlmostEqual(merged[0]["start"], 0.0)
        self.assertAlmostEqual(merged[0]["end"], 0.9)
        self.assertEqual(merged[1]["text"], "later line")

    def test_transcript_uses_timestamped_segments(self):
        rec = {
            "filename": "clip_a.mp4",
            "path": "/path/to/clips/clip_a.mp4",
            "created": "2024-01-01T00:00:00",
            "duration": 30,
            "summary": "Harbor walk",
            "tags": ["harbor"],
            "transcript": "we're moving past the pier",
            "language": "en",
            "segments": [
                {"start": 12.0, "end": 14.0, "text": "we're moving"},
                {"start": 14.2, "end": 16.0, "text": "past the pier"},
            ],
            "frame_notes": [
                {"time": 24.0, "note": "pier railing in frame"},
            ],
        }
        lines = self.mod.format_record_md_lines(rec)
        text = "\n".join(lines)
        self.assertIn("## clip_a.mp4", text)
        self.assertIn("- **Transcript (en):**", text)
        self.assertIn("[0:12] we're moving", text)
        self.assertIn("[0:14] past the pier", text)
        self.assertIn("[0:24] frame: pier railing in frame", text)
        # Plain blob should not replace timed lines.
        self.assertNotIn("we're moving past the pier", text.split("Transcript", 1)[-1].split("\n")[0])

    def test_fallback_plain_transcript_without_segments(self):
        rec = {
            "filename": "old.mp4",
            "path": "/path/to/clips/old.mp4",
            "created": "?",
            "duration": 10,
            "transcript": "hello there",
            "language": "en",
            "segments": [],
        }
        lines = self.mod.format_record_md_lines(rec)
        text = "\n".join(lines)
        self.assertIn("- **Transcript (en):** hello there", text)
        self.assertNotIn("[0:", text)

    def test_no_speech_fallback(self):
        rec = {
            "filename": "silent.mp4",
            "path": "/path/to/clips/silent.mp4",
            "duration": 5,
            "transcript": "",
            "segments": [],
        }
        text = "\n".join(self.mod.format_record_md_lines(rec))
        self.assertIn("(no speech)", text)

    def test_rewrite_md_from_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            jsonl = os.path.join(tmp, "video_index.jsonl")
            rows = [
                {
                    "filename": "a.mp4",
                    "path": "/path/to/a.mp4",
                    "duration": 8,
                    "transcript": "one two",
                    "segments": [
                        # Gap + durations large enough that merge_segments_for_md keeps them apart.
                        {"start": 1.0, "end": 3.0, "text": "one"},
                        {"start": 4.0, "end": 6.0, "text": "two"},
                    ],
                    "frame_notes": [{"time": 7.0, "note": "wave"}],
                },
                {
                    "filename": "b.mp4",
                    "path": "/path/to/b.mp4",
                    "duration": 3,
                    "transcript": "plain only",
                    "segments": [],
                },
            ]
            with open(jsonl, "w", encoding="utf-8") as f:
                for row in rows:
                    f.write(json.dumps(row) + "\n")
            # Stale markdown that must be fully replaced.
            stale = os.path.join(tmp, "video_index.md")
            with open(stale, "w", encoding="utf-8") as f:
                f.write("# stale\nno segments here\n")

            path = self.mod.rewrite_md_from_jsonl(tmp)
            self.assertEqual(path, stale)
            with open(stale, encoding="utf-8") as f:
                body = f.read()
            self.assertIn("# Video index", body)
            self.assertIn("## a.mp4", body)
            self.assertIn("[0:01] one", body)
            self.assertIn("[0:04] two", body)
            self.assertIn("[0:07] frame: wave", body)
            self.assertIn("## b.mp4", body)
            self.assertIn("plain only", body)
            self.assertNotIn("stale", body)

    def test_rebuild_md_mirrors_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            mir = os.path.join(tmp, "mir")
            os.makedirs(out)
            os.makedirs(mir)
            with open(os.path.join(out, "video_index.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "filename": "c.mp4",
                    "path": "/path/to/c.mp4",
                    "duration": 3700,
                    "transcript": "long clip",
                    "segments": [{"start": 3600.0, "end": 3605.0, "text": "hour mark"}],
                }) + "\n")
            # Existing mirror file — inode must be preserved.
            dst = os.path.join(mir, "video_index.md")
            with open(dst, "w", encoding="utf-8") as f:
                f.write("old mirror\n")
            inode_before = os.stat(dst).st_ino

            class Args:
                dry_run = False
                no_mirror = False
                mirror_dir = mir

            rc = self.mod.rebuild_md_only(out, Args())
            self.assertEqual(rc, 0)
            with open(os.path.join(out, "video_index.md"), encoding="utf-8") as f:
                md = f.read()
            self.assertIn("[1:00:00] hour mark", md)
            with open(dst, encoding="utf-8") as f:
                mirrored = f.read()
            self.assertEqual(mirrored, md)
            self.assertEqual(os.stat(dst).st_ino, inode_before)
            # Overwrite same filenames only — never create "video_index.md (1)" etc.
            names = sorted(os.listdir(mir))
            self.assertEqual(names, ["video_index.jsonl", "video_index.md"])
            self.assertTrue(all("(" not in n for n in names))


if __name__ == "__main__":
    unittest.main()
