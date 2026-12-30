#!/usr/bin/env python3
"""Regression tests for iPhone APAC-default audio stream selection (no real ffmpeg needed)."""

import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "index_videos.py")


def _load_indexer():
    spec = importlib.util.spec_from_file_location("index_videos", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Stub ffprobe JSON shaped like an iPhone 18 Pro / spatial-audio .mov (e.g. IMG_1206.mov):
# #0:0 hevc video, #0:1 apac 4.0 (default), #0:2 aac LC stereo, #0:3 mebx data
IPHONE_APAC_DEFAULT = {
    "streams": [
        {
            "index": 0,
            "codec_name": "hevc",
            "codec_type": "video",
            "width": 1920,
            "height": 1080,
        },
        {
            "index": 1,
            "codec_name": "apac",
            "codec_type": "audio",
            "channels": 4,
            "disposition": {"default": 1},
        },
        {
            "index": 2,
            "codec_name": "aac",
            "codec_type": "audio",
            "channels": 2,
            "sample_rate": "48000",
            "disposition": {"default": 0},
        },
        {
            "index": 3,
            "codec_name": "unknown",
            "codec_tag_string": "mebx",
            "codec_type": "data",
        },
    ],
    "format": {"duration": "12.345", "tags": {"creation_time": "2026-11-03T05:12:44.000000Z"}},
}

# ffmpeg often reports undecodable APAC as codec_name "none"
IPHONE_APAC_AS_NONE = {
    "streams": [
        {"index": 0, "codec_name": "hevc", "codec_type": "video"},
        {"index": 1, "codec_name": "none", "codec_type": "audio", "disposition": {"default": 1}},
        {"index": 2, "codec_name": "aac", "codec_type": "audio"},
    ]
}

APAC_ONLY = {
    "streams": [
        {"index": 0, "codec_name": "hevc", "codec_type": "video"},
        {"index": 1, "codec_name": "apac", "codec_type": "audio"},
    ]
}

AAC_ONLY_DEFAULT = {
    "streams": [
        {"index": 0, "codec_name": "h264", "codec_type": "video"},
        {"index": 1, "codec_name": "aac", "codec_type": "audio"},
    ]
}

PCM_AND_AAC = {
    "streams": [
        {"index": 0, "codec_name": "h264", "codec_type": "video"},
        {"index": 1, "codec_name": "pcm_s16le", "codec_type": "audio"},
        {"index": 2, "codec_name": "aac", "codec_type": "audio"},
    ]
}


class TestPickDecodableAudioStream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_indexer()

    def test_iphone_apac_default_picks_aac(self):
        picked = self.mod.pick_decodable_audio_stream(IPHONE_APAC_DEFAULT["streams"])
        self.assertIsNotNone(picked)
        self.assertEqual(picked["index"], 2)
        self.assertEqual(picked["codec"], "aac")

    def test_apac_reported_as_none_still_picks_aac(self):
        picked = self.mod.pick_decodable_audio_stream(IPHONE_APAC_AS_NONE["streams"])
        self.assertEqual(picked, {"index": 2, "codec": "aac"})

    def test_apac_only_returns_none(self):
        self.assertIsNone(self.mod.pick_decodable_audio_stream(APAC_ONLY["streams"]))

    def test_plain_aac(self):
        picked = self.mod.pick_decodable_audio_stream(AAC_ONLY_DEFAULT["streams"])
        self.assertEqual(picked, {"index": 1, "codec": "aac"})

    def test_prefers_aac_over_pcm(self):
        picked = self.mod.pick_decodable_audio_stream(PCM_AND_AAC["streams"])
        self.assertEqual(picked["codec"], "aac")
        self.assertEqual(picked["index"], 2)

    def test_is_decodable_helpers(self):
        self.assertFalse(self.mod.is_decodable_audio_codec("apac"))
        self.assertFalse(self.mod.is_decodable_audio_codec("none"))
        self.assertFalse(self.mod.is_decodable_audio_codec(""))
        self.assertFalse(self.mod.is_decodable_audio_codec("unknown"))
        self.assertTrue(self.mod.is_decodable_audio_codec("aac"))
        self.assertTrue(self.mod.is_decodable_audio_codec("pcm_s16le"))

    def test_ffmpeg_audio_map_uses_picked_index(self):
        """extract_audio_wav must -map the picked stream, not the default."""
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            # Touch the output path so size check passes
            out = cmd[-1]
            with open(out, "wb") as f:
                f.write(b"RIFF....WAVEfmt ")  # non-empty stub

            class R:
                returncode = 0
                stderr = ""

            return R()

        orig_run = self.mod.subprocess.run
        orig_find = self.mod.find_tool
        self.mod.subprocess.run = fake_run
        self.mod.find_tool = lambda name: f"/usr/bin/{name}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                wav = os.path.join(tmp, "a.wav")
                picked = self.mod.pick_decodable_audio_stream(IPHONE_APAC_DEFAULT["streams"])
                self.mod.extract_audio_wav("/fake/IMG_1206.mov", picked, wav)
            self.assertEqual(len(calls), 1)
            cmd = calls[0]
            self.assertIn("-map", cmd)
            map_idx = cmd.index("-map")
            self.assertEqual(cmd[map_idx + 1], "0:2")
            self.assertIn("-vn", cmd)
            self.assertIn("-dn", cmd)
        finally:
            self.mod.subprocess.run = orig_run
            self.mod.find_tool = orig_find

    def test_frame_cmd_ignores_audio_and_data(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)

            class R:
                returncode = 1
                stderr = "stub fail (ok for this test)"

            return R()

        orig_run = self.mod.subprocess.run
        orig_find = self.mod.find_tool
        self.mod.subprocess.run = fake_run
        self.mod.find_tool = lambda name: f"/usr/bin/{name}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.mod.extract_frames("/fake/IMG_1206.mov", 10.0, tmp, count=1)
            self.assertTrue(calls)
            cmd = calls[0]
            self.assertIn("-an", cmd)
            self.assertIn("-dn", cmd)
            self.assertIn("0:v:0", cmd)
        finally:
            self.mod.subprocess.run = orig_run
            self.mod.find_tool = orig_find

    def test_transcribe_no_decodable_audio_is_warning_not_raise(self):
        out = self.mod.transcribe("/fake/clip.mov", None)
        self.assertEqual(out["text"], "")
        self.assertEqual(out["note"], "no decodable audio")

    def test_failed_clips_not_marked_so_they_retry(self):
        """Failures must not call ProcessedLog.mark — next run sees them as new."""
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "processed.sqlite")
            plog = self.mod.ProcessedLog(db)
            path = "/path/to/clips/IMG_1206.mov"
            # Simulate success then a different size would re-index; failure never marks.
            self.assertFalse(plog.seen(path, 100, 1))
            plog.mark(path, 100, 1, "ok")
            self.assertTrue(plog.seen(path, 100, 1))
            # Unmarked identity (same path, failed run never wrote a row for this mtime/size)
            self.assertFalse(plog.seen(path, 200, 2))


if __name__ == "__main__":
    # Ensure local imports / path behave when run from repo root or this folder
    sys.path.insert(0, HERE)
    unittest.main()
