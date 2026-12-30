#!/usr/bin/env python3
"""Check the repository for personal information and secrets.

Reports locations and rule names only, never the matching values.
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@((?:[A-Za-z0-9\-]+\.)+[A-Za-z]{2,63})")
DRIVE = re.compile(
    r"(?:drive|docs|drive\.usercontent)\.google\.com"
    r"|googleusercontent\.com/(?:d/|drive)"
    r"|(?:drive|folder|file|spreadsheet|document|gdrive|google_drive)[_ -]?id"
    r"""["']?\s*[:=]\s*["']?[A-Za-z0-9_-]{19,}""",
    re.I,
)
# Bare Google Drive / Docs identifiers are commonly 25-44 characters and start with 1.
DRIVE_ID = re.compile(r"(?<![A-Za-z0-9_-])1[A-Za-z0-9_-]{24,63}(?![A-Za-z0-9_-])")
PATHS = re.compile(
    r"(?<![A-Za-z0-9_])/(?:Users|home|Volumes)/[^/\s\"'\x60<>]+"
    r"|/(?:Users|home)/[^/\s\"'\x60<>]+/"
    r"|/Volume[s]/[^\s\"'\x60<>]+"
    r"|[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>]+",
    re.I,
)
CLOUD = re.compile(
    r"Library[\\/]+CloudStorage"
    r"|[G]oogleDrive-[^\s\"'\x60<>]+"
    r"|Library[\\/]+Mobile Documents[\\/]+com~apple~CloudDocs",
    re.I,
)

PRIVATE_NAMES = {
    "config.local.json", "video_index.md", "video_index.jsonl",
    "status.txt", "status.json", "python_path.txt", "privacy.local.json",
}
PRIVATE_SUFFIXES = {
    ".sqlite", ".sqlite3", ".db", ".mov", ".mp4", ".m4v", ".avi", ".mkv",
    ".wav", ".mp3", ".m4a", ".pem", ".key", ".p12", ".log",
    ".fcpxml",
}


def git(*args, cwd=None):
    return subprocess.check_output(["git"] + list(args), cwd=cwd)


def allowed_email(address, domain):
    address = address.lower()
    domain = domain.lower()
    local = address.rsplit("@", 1)[0]
    if domain in ("example.com"):
        return True
    if domain == "users.noreply.github.com":
        return True
    if address == "noreply@github.com":
        return True
    return False


def looks_like_drive_id(token):
    return (
        any(c.isupper() for c in token)
        and any(c.islower() for c in token)
        and any(c.isdigit() for c in token)
    )


def strip_commit_signatures(content):
    """Remove gpgsig / mergetag armor from git commit objects before scanning.

    Base64 signature payloads often match Drive-id-like tokens and are not
    personal data. Line numbers in findings stay aligned with the raw object
    because removed lines are replaced with blanks.
    """
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="replace")
        as_bytes = True
    else:
        text = content
        as_bytes = False
    lines = text.splitlines(keepends=True)
    out = []
    skipping = False
    for line in lines:
        if not skipping and re.match(r"^(gpgsig|mergetag) ", line):
            skipping = True
            out.append("\n" if line.endswith("\n") else "")
            continue
        if skipping:
            # Signature block ends at a line that is not a leading-space continuation.
            if line.startswith(" "):
                out.append("\n" if line.endswith("\n") else "")
                continue
            skipping = False
        out.append(line)
    result = "".join(out)
    return result.encode("utf-8") if as_bytes else result


class Scanner:
    def __init__(self, root):
        self.root = Path(root)
        self.findings = set()
        self.private_terms = []
        local = self.root / "privacy.local.json"
        if local.is_file():
            data = json.loads(local.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
                raise SystemExit("privacy.local.json must be a JSON list of strings.")
            self.private_terms = [x.casefold() for x in data if x.strip()]

    def add(self, where, line, rule):
        self.findings.add((where, line, rule))

    def text(self, where, content):
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        for n, original in enumerate(content.splitlines(), 1):
            line = original
            for _ in range(2):
                line = html.unescape(unquote(line))
            line = line.replace("\\/", "/")
            for m in EMAIL.finditer(line):
                if not allowed_email(m.group(0), m.group(1)):
                    self.add(where, n, "email address")
            if DRIVE.search(line) or any(looks_like_drive_id(m.group(0)) for m in DRIVE_ID.finditer(line)):
                self.add(where, n, "Google Drive/Docs link or identifier")
            if PATHS.search(line):
                self.add(where, n, "absolute personal or external-drive path")
            if CLOUD.search(line):
                self.add(where, n, "personal cloud-storage path")
            folded = line.casefold()
            if any(term in folded for term in self.private_terms):
                self.add(where, n, "locally configured private term")

    def filename(self, where, name):
        self.text(where + " (filename)", name)
        p = Path(name)
        low = p.name.lower()
        if (
            low in PRIVATE_NAMES
            or low.endswith(".local.json")
            or low.endswith(".local.yaml")
            or low.endswith(".local.yml")
            or low == ".env"
            or (low.startswith(".env.") and low != ".env.example")
            or p.suffix.lower() in PRIVATE_SUFFIXES
            or re.search(r"\.sqlite(?:3)?-(?:journal|wal|shm)$", low)
            or "video-index" in p.parts[:-1]
            or "video-timelines" in p.parts[:-1]
        ):
            self.add(where, 0, "private file, media, or generated output")


def gitleaks_binary():
    binary = os.environ.get("GITLEAKS_BIN") or shutil.which("gitleaks")
    if not binary:
        raise SystemExit(
            "Gitleaks is required. Install it with: brew install gitleaks "
            "(or bash scripts/install-gitleaks.sh, which prints the binary path)."
        )
    return binary


def run_gitleaks(binary, root, target, scanner, label, mapping=None):
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [
            binary, "dir", str(target),
            "--config", str(Path(root) / ".gitleaks.toml"),
            "--redact", "--no-banner", "--no-color", "--log-level", "error",
            "--ignore-gitleaks-allow", "--max-archive-depth", "2",
            "--report-format", "json", "--report-path", str(report),
        ]
        # Run outside the repo so a repository .gitleaksignore cannot suppress findings.
        p = subprocess.run(cmd, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if p.returncode not in (0, 1):
            sys.stderr.write(p.stderr.decode(errors="replace"))
            raise SystemExit("Gitleaks could not complete the scan.")
        items = json.loads(report.read_text() or "[]") if report.exists() else []
        for item in items:
            f = item.get("File", "")
            try:
                rel = str(Path(f).resolve().relative_to(Path(target).resolve()))
            except ValueError:
                rel = Path(f).name
            where = (mapping or {}).get(rel, f"{label}: {rel}")
            scanner.add(where, item.get("StartLine", 0), "secret: " + item.get("RuleID", "unknown"))
        if p.returncode == 1 and not items:
            scanner.add(label, 0, "secret detected by Gitleaks")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--tree", action="store_true", help="Scan current tracked and untracked, non-ignored files")
    mode.add_argument("--staged", action="store_true", help="Scan staged files only")
    mode.add_argument("--history", action="store_true", help="Scan all commits reachable from local branches, tags, and HEAD")
    mode.add_argument("--message", metavar="FILE", help="Scan a commit message")
    ap.add_argument("--ref", action="append", help="Include another revision in a history scan")
    args = ap.parse_args()

    root = Path(git("rev-parse", "--show-toplevel").decode().strip())
    os.chdir(root)
    scanner = Scanner(root)
    binary = gitleaks_binary()
    all_modes = not (args.tree or args.staged or args.history or args.message)

    if args.message:
        scanner.text("commit message", Path(args.message).read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copyfile(args.message, Path(tmp) / "message.txt")
            run_gitleaks(binary, root, tmp, scanner, "commit message", {"message.txt": "commit message"})
        return finish(scanner)

    def scan_entries(entries, label):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in entries:
                scanner.filename(name, name)
                scanner.text(name, data)
                dest = Path(tmp) / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            run_gitleaks(binary, root, tmp, scanner, label, {name: name for name, _ in entries})

    def blob(sha):
        return git("cat-file", "blob", sha)

    if args.tree or all_modes:
        names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
        entries = []
        for name in sorted(set(n for n in names if n)):
            p = root / name
            if p.is_symlink():
                entries.append((name, os.readlink(p).encode()))
            elif p.is_file():
                entries.append((name, p.read_bytes()))
        scan_entries(entries, "tree")

    if args.staged:
        staged = set(n for n in git("diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR", "--no-renames").decode().split("\0") if n)
        entries = []
        for rec in git("ls-files", "--stage", "-z").split(b"\0"):
            if not rec:
                continue
            meta, name = rec.split(b"\t", 1)
            name = name.decode()
            _, sha, stage = meta.decode().split()
            if name in staged and stage == "0":
                entries.append((name, git("cat-file", "-p", sha)))
        scan_entries(entries, "staged")

    if args.history or all_modes:
        revisions = ["--branches", "--tags", "HEAD"] + (args.ref or [])
        commits = git("rev-list", *revisions).decode().split()
        seen = {}
        for commit in commits:
            short = commit[:8]
            scanner.text(
                f"commit {short} (metadata)",
                strip_commit_signatures(git("cat-file", "commit", commit)),
            )
            for rec in git("ls-tree", "-r", "-z", commit).split(b"\0"):
                if not rec:
                    continue
                meta, name = rec.split(b"\t", 1)
                _, typ, sha = meta.decode().split()
                key = (name.decode(), sha)
                if key not in seen:
                    seen[key] = (short, typ)

        with tempfile.TemporaryDirectory() as tmp:
            mapping = {}
            for i, ((name, sha), (short, typ)) in enumerate(seen.items()):
                where = f"history {short}:{name}"
                scanner.filename(where, name)
                if typ != "blob":
                    scanner.add(where, 0, "unsupported submodule")
                    continue
                data = git("cat-file", "blob", sha)
                scanner.text(where, data)
                # Keep the original basename because some secret rules depend on it.
                rel = str(Path(str(i)) / Path(name).name)
                dest = Path(tmp) / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                mapping[rel] = where
            run_gitleaks(binary, root, tmp, scanner, "history", mapping)
        for tag in git("for-each-ref", "--format=%(objectname) %(objecttype)", "refs/tags").decode().splitlines():
            sha, typ = tag.split()
            if typ == "tag":
                scanner.text("annotated tag", git("cat-file", "tag", sha))
        print(f"Scanned {len(commits)} commit(s).")

    return finish(scanner)


def finish(scanner):
    if scanner.findings:
        for where, line, rule in sorted(scanner.findings):
            loc = f"{where}:{line}" if line else where
            print(f"FAIL {loc}: {rule}", file=sys.stderr)
        print(
            "Privacy check failed. Move personal values to gitignored local config. "
            "If a secret was already pushed, revoke it.",
            file=sys.stderr,
        )
        return 1
    print("Privacy check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
