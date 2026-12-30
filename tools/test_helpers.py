#!/usr/bin/env python3
"""Tests for tools/ helper scripts: arg parsing and path resolution (mocked binaries)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
VIDX = REPO / "video-indexer"


class TestHelperScripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.cfg_dir = self.root / "video-indexer"
        self.media = self.root / "media"
        for p in (self.home, self.bin, self.cfg_dir, self.media):
            p.mkdir(parents=True)

        # Copy only what the scripts need so config.local.json stays isolated.
        for name in ("local_settings.py",):
            shutil.copy2(VIDX / name, self.cfg_dir / name)

        self.env = {
            k: v for k, v in os.environ.items()
            if k not in ("RVM_DIR", "WHISPER_BIN", "OUTPUT_DIR", "VIDEO_INDEX_CONFIG",
                         "TEXT_MODEL", "OLLAMA_URL")
        }
        self.env["HOME"] = str(self.home)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.env["VIDEO_INDEX_CONFIG"] = str(self.cfg_dir / "config.local.json")
        # Keep a PATH that can still find bash/python when tests shrink PATH.
        self.system_path = os.pathsep.join(
            p for p in os.environ.get("PATH", "").split(os.pathsep) if p
        )
        self.bash = shutil.which("bash") or "/bin/bash"

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, data):
        path = self.cfg_dir / "config.local.json"
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        return path

    def write_exe(self, path: Path, body: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def isolated_path(self, *extra):
        """PATH with only our fake bin (+ optional dirs) and symlinks to bash/python3.

        Avoid adding /usr/bin wholesale so system ffmpeg/ffprobe stay hidden.
        """
        support = self.root / "support-bin"
        support.mkdir(exist_ok=True)
        for need in (
            "bash", "python3", "dirname", "basename", "head", "tr",
            "ls", "mv", "mkdir", "rm", "cat", "chmod", "uname",
        ):
            found = shutil.which(need, path=self.system_path)
            if not found:
                continue
            dest = support / need
            if not dest.exists():
                dest.symlink_to(found)
        parts = [str(self.bin), str(support), *[str(p) for p in extra]]
        seen = set()
        out = []
        for p in parts:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return os.pathsep.join(out)

    def run_sh(self, script, *args, check=False):
        cmd = [self.bash, str(TOOLS / script), *args]
        return subprocess.run(
            cmd, env=self.env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(REPO),
        )

    def test_cutout_usage_without_file(self):
        p = self.run_sh("cutout.sh")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Usage:", p.stderr + p.stdout)

    def test_cutout_missing_ffmpeg(self):
        clip = self.media / "clip.MP4"
        clip.write_bytes(b"not-a-real-video")
        # PATH has no ffmpeg/ffprobe
        self.env["PATH"] = self.isolated_path()
        p = self.run_sh("cutout.sh", str(clip))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("ffmpeg", (p.stderr + p.stdout).lower())

    def test_cutout_missing_rvm_dir(self):
        clip = self.media / "clip.MP4"
        clip.write_bytes(b"x")
        self.write_exe(self.bin / "ffmpeg", "exit 0")
        self.write_exe(self.bin / "ffprobe", "exit 0")
        missing = self.root / "no-rvm"
        self.env["RVM_DIR"] = str(missing)
        p = self.run_sh("cutout.sh", str(clip))
        self.assertNotEqual(p.returncode, 0)
        combined = p.stderr + p.stdout
        self.assertIn("RobustVideoMatting not found", combined)
        self.assertIn("setup_rvm.sh", combined)

    def test_cutout_rvm_from_config(self):
        clip = self.media / "clip.MP4"
        clip.write_bytes(b"x")
        rvm = self.root / "RVM"
        rvm.mkdir()
        (rvm / "inference.py").write_text("# stub\n", encoding="utf-8")
        (rvm / "rvm_mobilenetv3.pth").write_bytes(b"stub")
        venv_bin = rvm / "venv" / "bin"
        venv_bin.mkdir(parents=True)
        self.write_exe(venv_bin / "python", "exit 0")
        self.write_config({"rvm_dir": str(rvm)})

        # ffprobe returns landscape size + fps; then fail early in ffmpeg scale
        # by making ffmpeg succeed for probe path resolution checks only.
        log = self.root / "ffprobe.log"
        self.write_exe(
            self.bin / "ffprobe",
            textwrap.dedent(f"""\
            # fake ffprobe: width / height / fps depending on query
            args="$*"
            if echo "$args" | grep -q width; then echo 1920; exit 0; fi
            if echo "$args" | grep -q height; then echo 1080; exit 0; fi
            if echo "$args" | grep -q r_frame_rate; then echo 30/1; exit 0; fi
            echo 0
            """),
        )
        self.write_exe(
            self.bin / "ffmpeg",
            textwrap.dedent(f"""\
            echo "ffmpeg $*" >> "{log}"
            # create a dummy output file named in -i/-y args when possible
            exit 0
            """),
        )
        # Make RVM python create a png sequence so step 3 can "run"
        png_maker = textwrap.dedent(f"""\
            #!/bin/bash
            # Parse --output-composition
            out=""
            prev=""
            for a in "$@"; do
              if [ "$prev" = "--output-composition" ]; then out="$a"; fi
              prev="$a"
            done
            mkdir -p "$out"
            # minimal valid-looking frame name; ffmpeg is mocked
            echo stub > "$out/0001.png"
            exit 0
            """)
        self.write_exe(venv_bin / "python", png_maker)

        # cutout.sh calls repo local_settings.py, which honors VIDEO_INDEX_CONFIG.
        self.env.pop("RVM_DIR", None)
        p = self.run_sh("cutout.sh", str(clip), "--device", "cpu")
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        self.assertIn("Done:", p.stdout)
        out = self.media / "clip_cutout.mov"
        # ffmpeg is mocked so the .mov may not exist as a real file; the script
        # still prints Done with the expected path.
        self.assertIn(str(out), p.stdout)
        self.assertIn("device=cpu", p.stdout)

    def test_cutout_rejects_bad_device(self):
        clip = self.media / "clip.MP4"
        clip.write_bytes(b"x")
        p = self.run_sh("cutout.sh", str(clip), "--device", "cuda")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Invalid --device", p.stderr + p.stdout)

    def test_subtitle_usage(self):
        p = self.run_sh("subtitle_final.sh")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Usage:", p.stderr + p.stdout)

    def test_subtitle_missing_whisper(self):
        clip = self.media / "final.mov"
        clip.write_bytes(b"x")
        # No mlx_whisper on PATH or in ~/whisper-env
        self.env["PATH"] = self.isolated_path()
        p = self.run_sh("subtitle_final.sh", str(clip))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("mlx_whisper not found", p.stderr + p.stdout)

    def test_subtitle_whisper_bin_env_and_defaults(self):
        clip = self.media / "final.mov"
        clip.write_bytes(b"x")
        whisper = self.bin / "mlx_whisper"
        log = self.root / "whisper.log"
        self.write_exe(
            whisper,
            textwrap.dedent(f"""\
            echo "$*" > "{log}"
            # emulate writing <stem>.srt next to the clip
            clip=""
            outdir=""
            prev=""
            for a in "$@"; do
              if [ -z "$clip" ] && [ "${{a#-}}" = "$a" ]; then clip="$a"; fi
              if [ "$prev" = "--output-dir" ]; then outdir="$a"; fi
              prev="$a"
            done
            base="$(basename "${{clip%.*}}")"
            printf '1\\n00:00:00,000 --> 00:00:01,000\\nhello\\n' > "$outdir/$base.srt"
            """),
        )
        self.env["WHISPER_BIN"] = str(whisper)
        # Ensure PATH does not accidentally provide another mlx_whisper first
        # (WHISPER_BIN should win via local_settings / env).
        p = self.run_sh("subtitle_final.sh", str(clip))
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        srt = self.media / "final.srt"
        self.assertTrue(srt.is_file())
        args = log.read_text(encoding="utf-8")
        self.assertIn("whisper-small.en-mlx", args)
        self.assertIn("--word-timestamps True", args)
        self.assertIn("--max-line-width 16", args)
        self.assertIn("--max-line-count 1", args)

    def test_subtitle_custom_model_width_lines(self):
        clip = self.media / "final.mov"
        clip.write_bytes(b"x")
        whisper = self.bin / "mlx_whisper"
        log = self.root / "whisper2.log"
        self.write_exe(
            whisper,
            textwrap.dedent(f"""\
            echo "$*" > "{log}"
            clip=""; outdir=""; prev=""
            for a in "$@"; do
              if [ -z "$clip" ] && [ "${{a#-}}" = "$a" ]; then clip="$a"; fi
              if [ "$prev" = "--output-dir" ]; then outdir="$a"; fi
              prev="$a"
            done
            base="$(basename "${{clip%.*}}")"
            echo ok > "$outdir/$base.srt"
            """),
        )
        self.env["WHISPER_BIN"] = str(whisper)
        p = self.run_sh(
            "subtitle_final.sh", str(clip),
            "--model", "mlx-community/whisper-tiny.en-mlx",
            "--width", "20",
            "--lines", "2",
        )
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        args = log.read_text(encoding="utf-8")
        self.assertIn("whisper-tiny.en-mlx", args)
        self.assertIn("--max-line-width 20", args)
        self.assertIn("--max-line-count 2", args)

    def test_subtitle_whisper_from_home_env(self):
        clip = self.media / "final.mov"
        clip.write_bytes(b"x")
        home_bin = self.home / "whisper-env" / "bin"
        home_bin.mkdir(parents=True)
        self.write_exe(
            home_bin / "mlx_whisper",
            textwrap.dedent(f"""\
            clip=""; outdir=""; prev=""
            for a in "$@"; do
              if [ -z "$clip" ] && [ "${{a#-}}" = "$a" ]; then clip="$a"; fi
              if [ "$prev" = "--output-dir" ]; then outdir="$a"; fi
              prev="$a"
            done
            base="$(basename "${{clip%.*}}")"
            echo ok > "$outdir/$base.srt"
            """),
        )
        self.env["PATH"] = self.isolated_path()  # no mlx_whisper on PATH
        p = self.run_sh("subtitle_final.sh", str(clip))
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        self.assertTrue((self.media / "final.srt").is_file())

    def test_local_settings_rvm_and_whisper(self):
        rvm = self.root / "custom-rvm"
        whisper = self.root / "bin" / "custom_whisper"
        self.write_config({"rvm_dir": str(rvm), "whisper_bin": str(whisper)})
        # Call the real helper with VIDEO_INDEX_CONFIG pointing at our temp config
        env = dict(self.env)
        p = subprocess.run(
            [sys.executable, str(VIDX / "local_settings.py"), "rvm"],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertEqual(Path(p.stdout.strip()), rvm.resolve())

        p2 = subprocess.run(
            [sys.executable, str(VIDX / "local_settings.py"), "whisper_bin"],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)
        self.assertEqual(Path(p2.stdout.strip()), whisper.resolve())

    def test_parse_srt_roundtrip(self):
        sys.path.insert(0, str(VIDX))
        from srt_export import cues_to_srt, parse_srt
        src = "1\n00:00:00,000 --> 00:00:01,500\nHello world\n\n2\n00:00:01,500 --> 00:00:02,000\nLine two\n"
        cues = parse_srt(src)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "Hello world")
        self.assertAlmostEqual(cues[0]["end"], 1.5)
        back = parse_srt(cues_to_srt(cues))
        self.assertEqual([c["text"] for c in back], ["Hello world", "Line two"])


if __name__ == "__main__":
    unittest.main()
