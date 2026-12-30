#!/usr/bin/env python3
"""Privacy scanner and hook tests. Sensitive-looking samples are assembled at runtime."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from privacy_check import Scanner, strip_commit_signatures  # noqa: E402


class TestPrivacy(unittest.TestCase):
    def found(self, value):
        with tempfile.TemporaryDirectory() as tmp:
            s = Scanner(tmp)
            s.text("sample", value)
            return bool(s.findings)

    def test_detects_private_values(self):
        samples = [
            "person" + "@" + "private-mail.test",
            "https://" + "drive.google" + ".com/drive/folders/abc",
            "https://" + "docs.google" + ".com/document/d/abc",
            "1" + "AbCdEfGhIj" + "0123456789" + "KlMnOp",
            "/" + "Users/person/clips",
            "/" + "home/person/clips",
            "/" + "Volumes/MyDrive/clips",
            "C:" + "\\Users\\person\\clips",
            "Library" + "/CloudStorage/provider",
            "GoogleDrive" + "-person" + "@example.com",
            "%2F" + "Users%2Fperson%2Fclips",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertTrue(self.found(sample))

    def test_allows_placeholders(self):
        for sample in [
            "you@example.com",
            "123+someone@users.noreply.github.com",
            "noreply@github.com",
            "~/Movies/video-index",
            "/path/to/clips",
            "/opt/homebrew/bin/python3",
            "ab" * 20,
        ]:
            with self.subTest(sample=sample):
                self.assertFalse(self.found(sample))

    def test_private_plan_and_timeline_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Scanner(tmp)
            s.filename("plans/trip.local.yaml", "trip.local.yaml")
            s.filename("out/video-timelines/Reel/x.fcpxml", "x.fcpxml")
            rules = {rule for _where, _line, rule in s.findings}
            self.assertIn("private file, media, or generated output", rules)

    def test_strips_gpgsig_false_positives(self):
        # Synthetic armor containing a Drive-id-shaped token in the signature only.
        fake_id = "1" + "AbCdEfGhIj" + "0123456789" + "KlMnOpQrStUvWx"
        raw = (
            "tree deadbeef\n"
            "author Test <test@example.com> 1 +0000\n"
            "committer Test <test@example.com> 1 +0000\n"
            "gpgsig -----BEGIN PGP SIGNATURE-----\n"
            f" {fake_id}\n"
            " -----END PGP SIGNATURE-----\n"
            "\n"
            "Safe commit message\n"
        )
        cleaned = strip_commit_signatures(raw)
        self.assertNotIn(fake_id, cleaned)
        self.assertIn("Safe commit message", cleaned)
        with tempfile.TemporaryDirectory() as tmp:
            s = Scanner(tmp)
            s.text("commit meta", cleaned)
            self.assertFalse(s.findings)

    def test_hooks_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ)
            env.update({
                "GIT_AUTHOR_NAME": "Test User",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test User",
                "GIT_COMMITTER_EMAIL": "test@example.com",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            })

            def run(*args, check=True):
                p = subprocess.run(args, cwd=root, env=env, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if check and p.returncode:
                    self.fail("Command failed: " + " ".join(args) + "\n" + p.stdout + p.stderr)
                return p

            (root / "scripts").mkdir()
            for name in ("privacy_check.py", "install-hooks.sh"):
                shutil.copy2(ROOT / "scripts" / name, root / "scripts" / name)
            shutil.copytree(ROOT / ".githooks", root / ".githooks")
            shutil.copy2(ROOT / ".gitleaks.toml", root / ".gitleaks.toml")
            run("git", "init", "-q")
            run("bash", "scripts/install-hooks.sh")
            (root / "README.md").write_text("Hello from a reusable project.\n")
            run("git", "add", ".")
            run("git", "commit", "-qm", "Initial generic commit")

            private = "person" + "@" + "private-mail.test"
            (root / "notes.txt").write_text(private + "\n")
            run("git", "add", "notes.txt")
            blocked = run("git", "commit", "-qm", "Add notes", check=False)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertNotIn(private, blocked.stdout + blocked.stderr)

            # Even if a commit bypasses local checks, the history scan must find it.
            run("git", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Unsafe history")
            run("git", "rm", "-q", "notes.txt")
            run("git", "commit", "-qm", "Remove notes")
            self.assertEqual(run(sys.executable, "scripts/privacy_check.py", "--tree").returncode, 0)
            self.assertNotEqual(run(sys.executable, "scripts/privacy_check.py", "--history", check=False).returncode, 0)

            (root / "other.txt").write_text("Another generic file.\n")
            run("git", "add", "other.txt")
            self.assertNotEqual(run("git", "commit", "-qm", "Contact " + private, check=False).returncode, 0)

            token = "ghp_" + "aB3dE5fG7hJ9kL2mN4pQ6rS8tU1vW0xY" + "zAbcD"
            (root / "token.txt").write_text("token = " + json.dumps(token) + "\n")
            run("git", "add", "token.txt")
            secret = run(sys.executable, "scripts/privacy_check.py", "--staged", check=False)
            self.assertNotEqual(secret.returncode, 0)
            self.assertIn("secret:", secret.stderr)
            self.assertNotIn(token, secret.stdout + secret.stderr)

            (root / "config.local.json").write_text("{}\n")
            run("git", "add", "-f", "config.local.json")
            private_file = run(sys.executable, "scripts/privacy_check.py", "--staged", check=False)
            self.assertIn("private file", private_file.stderr)


if __name__ == "__main__":
    unittest.main()
