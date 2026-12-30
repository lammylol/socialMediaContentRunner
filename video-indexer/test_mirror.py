#!/usr/bin/env python3
"""Generic tests for index mirroring (no personal paths or accounts)."""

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


class TestMirror(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_resolve_order_cli_env_config(self):
        self.assertIsNone(self.mod.resolve_mirror_dir(no_mirror=True))
        self.assertEqual(
            self.mod.resolve_mirror_dir(mirror_dir="/tmp/example-mirror"),
            os.path.abspath("/tmp/example-mirror"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.local.json")
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({
                    "mirror_dir": "~/CloudSync/YourFolder"
                }, f)
            loaded = self.mod.load_local_config(cfg)
            got = self.mod.resolve_mirror_dir(config=loaded)
            self.assertTrue(got.endswith("YourFolder"))

    def test_unconfigured_returns_none(self):
        old = os.environ.pop("VIDEO_INDEX_MIRROR_DIR", None)
        try:
            self.assertIsNone(self.mod.resolve_mirror_dir(config={}))
        finally:
            if old is not None:
                os.environ["VIDEO_INDEX_MIRROR_DIR"] = old

    def test_inplace_overwrite_preserves_inode(self):
        with tempfile.TemporaryDirectory() as srcdir, tempfile.TemporaryDirectory() as dstdir:
            src = os.path.join(srcdir, "video_index.md")
            dst = os.path.join(dstdir, "video_index.md")
            with open(dst, "w", encoding="utf-8") as f:
                f.write("old")
            inode_before = os.stat(dst).st_ino
            with open(src, "w", encoding="utf-8") as f:
                f.write("# index\nv2-longer-content\n")
            self.assertTrue(self.mod.mirror_file_content_changed(src, dst))
            self.mod.inplace_overwrite_file(src, dst)
            self.assertEqual(os.stat(dst).st_ino, inode_before)
            with open(dst, encoding="utf-8") as f:
                self.assertIn("v2-longer-content", f.read())
            self.assertFalse(self.mod.mirror_file_content_changed(src, dst))

    def test_mirror_allow_list_only(self):
        with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as mir:
            for name, body in (
                ("video_index.md", "md"),
                ("video_index.jsonl", '{"a":1}\n'),
                ("status.txt", "state: idle\n"),
                ("processed.sqlite", "NOPE"),
                ("indexer.log", "log"),
            ):
                with open(os.path.join(out, name), "w", encoding="utf-8") as f:
                    f.write(body)
            result = self.mod.mirror_index_files(out, mir)
            self.assertTrue(result.startswith("copied:"))
            self.assertTrue(os.path.isfile(os.path.join(mir, "video_index.md")))
            self.assertFalse(os.path.exists(os.path.join(mir, "processed.sqlite")))
            self.assertEqual(self.mod.mirror_index_files(out, mir), "unchanged")

    def test_skip_when_folder_missing(self):
        with tempfile.TemporaryDirectory() as out:
            with open(os.path.join(out, "status.txt"), "w", encoding="utf-8") as f:
                f.write("state: idle\n")
            missing = os.path.join(out, "no-such-folder")
            self.assertEqual(self.mod.mirror_index_files(out, missing), "skipped_missing")

    def test_maybe_mirror_dry_run_and_disabled(self):
        class A:
            dry_run = True
            no_mirror = False
            mirror_dir = None

        self.assertEqual(self.mod.maybe_mirror(A(), "/tmp"), "dry_run")

        class B:
            dry_run = False
            no_mirror = True
            mirror_dir = None

        self.assertEqual(self.mod.maybe_mirror(B(), "/tmp"), "disabled")


if __name__ == "__main__":
    unittest.main()
