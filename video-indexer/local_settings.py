#!/usr/bin/env python3
"""Shared local settings and migration helpers for the shell scripts."""
import glob
import json
import os
import plistlib
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LABEL = "org.local.videoindexer"


def config_path():
    override = (os.environ.get("VIDEO_INDEX_CONFIG") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(HERE, "config.local.json")


def load():
    p = config_path()
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit("Cannot read local configuration: " + str(e))
    if not isinstance(d, dict):
        raise SystemExit("Local configuration must be a JSON object.")
    return d


def absolute(p):
    return os.path.abspath(os.path.expanduser(str(p)))


def output_dir(d):
    if os.environ.get("OUTPUT_DIR"):
        return absolute(os.environ["OUTPUT_DIR"])
    if d.get("output_dir"):
        return absolute(d["output_dir"])
    previous = os.path.expanduser("~/Documents/SocialMedia/video-index")
    if os.path.isdir(previous) and any(
        os.path.exists(os.path.join(previous, n))
        for n in ("processed.sqlite", "python_path.txt", "video_index.jsonl")
    ):
        return previous
    return os.path.expanduser("~/Movies/video-index")


def valid_label(label):
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", label):
        raise SystemExit("Invalid launchd label in local configuration.")
    return label


def label(d):
    return valid_label(d.get("launchd_label") or DEFAULT_LABEL)


def launchctl(*args):
    try:
        return subprocess.run(["launchctl"] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)
    except FileNotFoundError:
        raise SystemExit("launchctl is required; nightly jobs are supported on macOS.")


def remove_jobs():
    """Remove current and previous indexer jobs, including renamed legacy jobs."""
    d = load()
    domain = "gui/{}".format(os.getuid())
    agents = os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents")
    jobs = {}

    def add(name, path=None):
        name = valid_label(name)
        jobs.setdefault(name, set())
        default_path = os.path.join(agents, name + ".plist")
        if os.path.exists(default_path):
            jobs[name].add(default_path)
        if path:
            jobs[name].add(path)

    add(label(d))
    add(DEFAULT_LABEL)
    extra = d.get("legacy_launchd_labels") or []
    if not isinstance(extra, list):
        raise SystemExit("legacy_launchd_labels must be a list.")
    for name in extra:
        add(name)

    # Find jobs created by earlier versions under a different label.
    for path in glob.glob(os.path.join(agents, "*.plist")):
        try:
            with open(path, "rb") as f:
                data = plistlib.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        args = data.get("ProgramArguments") or []
        if not isinstance(args, list):
            args = []
        args = list(args) + [data.get("Program") or ""]
        if any(isinstance(a, str) and os.path.basename(a) == "index_videos.py" for a in args):
            old = data.get("Label") or os.path.basename(path)[:-6]
            add(old, path)

    listed = launchctl("list")
    for line in listed.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            name = parts[-1].strip()
            if name.endswith(".videoindexer") and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
                add(name)

    for name in sorted(jobs):
        service = domain + "/" + name
        if launchctl("print", service).returncode == 0:
            print("==> Unloading " + name, file=sys.stderr)
            launchctl("bootout", service)
            if launchctl("print", service).returncode == 0:
                raise SystemExit("Could not unload existing job {}; stopping to avoid duplicate jobs.".format(name))
        for path in sorted(jobs[name]):
            if os.path.lexists(path):
                os.remove(path)
                print("==> Removed " + path, file=sys.stderr)


def render(src, dst, py, script, video, limit, out, hour):
    d = load()
    with open(src, "rb") as f:
        data = plistlib.load(f)
    data["Label"] = label(d)
    args = [py, script, video, "--limit", str(limit), "--notify"]
    data["ProgramArguments"] = args
    data["EnvironmentVariables"]["HOME"] = os.path.expanduser("~")
    data["EnvironmentVariables"]["OUTPUT_DIR"] = out
    data["WorkingDirectory"] = out
    data["StartCalendarInterval"]["Hour"] = int(hour)
    data["StandardOutPath"] = os.path.join(out, "launchd.log")
    data["StandardErrorPath"] = os.path.join(out, "launchd.log")
    if os.environ.get("VIDEO_INDEX_CONFIG"):
        data["EnvironmentVariables"]["VIDEO_INDEX_CONFIG"] = config_path()
    mode = os.environ.get("_INDEXER_MIRROR_MODE", "")
    if mode == "off":
        args.append("--no-mirror")
    elif mode == "set":
        args.extend(["--mirror-dir", os.environ["_INDEXER_MIRROR_DIR"]])
    with open(dst, "wb") as f:
        plistlib.dump(data, f, sort_keys=False)


def main():
    action = sys.argv[1]
    d = load()
    if action == "render":
        return render(*sys.argv[2:])
    if action == "remove":
        return remove_jobs()
    if action == "label":
        value = label(d)
    elif action == "output":
        value = output_dir(d)
    elif action in ("video", "mirror"):
        env, key = ("VIDEO_DIR", "video_dir") if action == "video" else ("VIDEO_INDEX_MIRROR_DIR", "mirror_dir")
        value = os.environ.get(env) or d.get(key) or ""
        if value:
            value = absolute(value)
    elif action == "vision":
        value = os.environ.get("VISION_MODEL") or d.get("vision_model") or "gemma3:4b"
    elif action == "rvm":
        value = os.environ.get("RVM_DIR") or d.get("rvm_dir") or "~/RobustVideoMatting"
        value = absolute(value)
    elif action == "whisper_bin":
        value = os.environ.get("WHISPER_BIN") or d.get("whisper_bin") or ""
        if value:
            value = absolute(value)
    elif action == "text_model":
        value = os.environ.get("TEXT_MODEL") or d.get("text_model") or ""
    elif action == "ollama_url":
        value = os.environ.get("OLLAMA_URL") or d.get("ollama_url") or "http://localhost:11434"
    elif action == "limit":
        value = d.get("nightly_limit", 50)
    elif action == "hour":
        value = d.get("nightly_hour", 2)
    else:
        raise SystemExit("Unknown action: " + action)
    print(value)


if __name__ == "__main__":
    main()
