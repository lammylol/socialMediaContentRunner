#!/usr/bin/env python3
"""Tests for local configuration and nightly-job migration, using a fake launchctl."""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

FAKE_LAUNCHCTL = r'''#!/usr/bin/env python3
import json, os, plistlib, sys
state = os.path.join(os.environ["HOME"], "launchctl-state.json")
try:
    with open(state) as f:
        jobs = json.load(f)
except FileNotFoundError:
    jobs = []
args = sys.argv[1:]
cmd = args[0]
if cmd == "list":
    print("PID\tStatus\tLabel")
    for j in jobs:
        print("-\t0\t" + j)
elif cmd == "print":
    sys.exit(0 if args[1].split("/", 2)[2] in jobs else 113)
elif cmd == "bootout":
    name = args[1].split("/", 2)[2]
    if os.environ.get("FAKE_BOOTOUT_FAIL"):
        sys.exit(1)
    if name in jobs:
        jobs.remove(name)
elif cmd == "bootstrap":
    with open(args[2], "rb") as f:
        jobs.append(plistlib.load(f)["Label"])
else:
    sys.exit(2)
with open(state, "w") as f:
    json.dump(jobs, f)
'''


class TestLocalSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.src = Path(self.tmp.name) / "src"
        self.clips = Path(self.tmp.name) / "clips & more"
        for p in (self.home, self.src, self.clips):
            p.mkdir()
        for name in ("index_videos.py", "local_settings.py", "install_nightly.sh",
                     "uninstall_nightly.sh", "videoindexer.plist"):
            shutil.copy2(HERE / name, self.src / name)
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        fake = self.bin / "launchctl"
        fake.write_text(FAKE_LAUNCHCTL)
        fake.chmod(0o755)
        self.env = {
            k: v for k, v in os.environ.items()
            if k not in ("OUTPUT_DIR", "VIDEO_DIR", "VISION_MODEL") and not k.startswith("VIDEO_INDEX_")
        }
        self.env["HOME"] = str(self.home)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.agents = self.home / "Library" / "LaunchAgents"
        self.agents.mkdir(parents=True)
        self.state = self.home / "launchctl-state.json"
        self.state.write_text("[]")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, *args, check=True):
        p = subprocess.run(list(args), env=self.env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if check and p.returncode:
            self.fail("Command failed: " + " ".join(args) + "\n" + p.stdout + p.stderr)
        return p

    def config(self, data):
        (self.src / "config.local.json").write_text(json.dumps(data))

    def jobs(self):
        return json.loads(self.state.read_text())

    def add_legacy(self):
        label = "com.example-channel.videoindexer"
        data = {"Label": label, "ProgramArguments": [sys.executable, str(self.src / "index_videos.py")]}
        (self.agents / (label + ".plist")).write_bytes(plistlib.dumps(data))
        unrelated = {"Label": "org.example.unrelated", "ProgramArguments": ["true"]}
        (self.agents / "org.example.unrelated.plist").write_bytes(plistlib.dumps(unrelated))
        self.state.write_text(json.dumps([label, "org.example.unrelated"]))
        return label

    def test_default_and_legacy_output(self):
        get = lambda: self.run_cmd(sys.executable, str(self.src / "local_settings.py"), "output").stdout.strip()
        self.assertEqual(get(), str(self.home / "Movies/video-index"))
        old = self.home / "Documents/SocialMedia/video-index"
        old.mkdir(parents=True)
        (old / "processed.sqlite").touch()
        self.assertEqual(get(), str(old))
        status = self.run_cmd(sys.executable, str(self.src / "index_videos.py"), "--status")
        self.assertIn(str(old), status.stdout)

    def test_indexer_reads_local_config(self):
        out = self.home / "index"
        mirror = self.home / "shared"
        out.mkdir()
        mirror.mkdir()
        (out / "video_index.md").write_text("# index\n")
        self.config({"video_dir": str(self.clips), "output_dir": str(out),
                     "mirror_dir": str(mirror), "notification_title": "Custom indexer",
                     "content_description": "a training video"})
        self.run_cmd(sys.executable, str(self.src / "index_videos.py"), "--sync-only")
        self.assertEqual((mirror / "video_index.md").read_text(), "# index\n")
        dry = self.run_cmd(sys.executable, str(self.src / "index_videos.py"), "--dry-run")
        self.assertEqual(dry.returncode, 0)
        code = (
            "import index_videos as m; m.apply_local_config(m.load_local_config()); "
            "print(m.NOTIFICATION_TITLE); print(m.CONTENT_DESCRIPTION)"
        )
        p = subprocess.run([sys.executable, "-c", code], cwd=self.src, env=self.env,
                           text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        self.assertEqual(p.stdout.splitlines(), ["Custom indexer", "a training video"])

    def test_install_migrates_legacy_and_uninstalls(self):
        legacy = self.add_legacy()
        self.config({"video_dir": str(self.clips), "nightly_limit": 12, "nightly_hour": 3})
        self.run_cmd("bash", str(self.src / "install_nightly.sh"))
        self.assertEqual(sorted(self.jobs()), ["org.example.unrelated", "org.local.videoindexer"])
        self.assertFalse((self.agents / (legacy + ".plist")).exists())
        with open(self.agents / "org.local.videoindexer.plist", "rb") as f:
            data = plistlib.load(f)
        self.assertEqual(data["ProgramArguments"][2:5], [os.path.realpath(self.clips), "--limit", "12"])
        self.assertEqual(data["StartCalendarInterval"]["Hour"], 3)

        self.run_cmd("bash", str(self.src / "install_nightly.sh"), str(self.clips))
        self.assertEqual(self.jobs().count("org.local.videoindexer"), 1)

        self.config({"video_dir": str(self.clips), "launchd_label": "org.example.custom"})
        self.run_cmd("bash", str(self.src / "install_nightly.sh"))
        self.assertEqual(sorted(self.jobs()), ["org.example.custom", "org.example.unrelated"])

        self.run_cmd("bash", str(self.src / "uninstall_nightly.sh"))
        self.assertEqual(self.jobs(), ["org.example.unrelated"])
        self.assertTrue((self.agents / "org.example.unrelated.plist").exists())

    def test_uninstall_removes_legacy_and_failure_stops_install(self):
        legacy = self.add_legacy()
        self.env["FAKE_BOOTOUT_FAIL"] = "1"
        p = self.run_cmd("bash", str(self.src / "install_nightly.sh"), str(self.clips), check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("org.local.videoindexer", self.jobs())
        del self.env["FAKE_BOOTOUT_FAIL"]
        self.run_cmd("bash", str(self.src / "uninstall_nightly.sh"))
        self.assertNotIn(legacy, self.jobs())


if __name__ == "__main__":
    unittest.main()
