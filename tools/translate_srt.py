#!/usr/bin/env python3
"""Translate an SRT file with the repo's Ollama helper; keep cue timings identical.

Usage:
  python3 tools/translate_srt.py /path/to/file.srt --lang ko [--out /path/to/file.ko.srt]
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
VIDX = os.path.join(REPO, "video-indexer")
sys.path.insert(0, VIDX)

from srt_export import cues_to_srt, parse_srt, translate_cues_ollama  # noqa: E402
import index_videos as idx  # noqa: E402
import local_settings as ls  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("srt", help="Source .srt path")
    ap.add_argument("--lang", default="ko", help="Target language code (default: ko)")
    ap.add_argument("--out", help="Output .srt path (default: <name>.<lang>.srt beside input)")
    ap.add_argument("--model", help="Ollama model override")
    args = ap.parse_args(argv)

    src = os.path.abspath(os.path.expanduser(args.srt))
    if not os.path.isfile(src):
        raise SystemExit("SRT not found: " + src)

    cfg = ls.load()
    idx.apply_local_config(cfg)
    model = (
        args.model
        or os.environ.get("TEXT_MODEL")
        or cfg.get("text_model")
        or idx.TEXT_MODEL
        or idx.VISION_MODEL
    )

    if not idx.ensure_ollama():
        raise SystemExit(
            "Ollama is not reachable at {}. Start Ollama and retry.".format(idx.OLLAMA_URL)
        )

    text = open(src, encoding="utf-8").read()
    cues = parse_srt(text)
    if not cues:
        raise SystemExit("No subtitle cues found in " + src)

    translated = translate_cues_ollama(
        cues,
        target_lang=args.lang,
        model=model,
        ollama_url=idx.OLLAMA_URL,
        generate_fn=lambda m, p: idx.ollama_generate(m, p),
    )
    out = args.out
    if not out:
        root, _ = os.path.splitext(src)
        out = "{}.{}.srt".format(root, args.lang)
    out = os.path.abspath(os.path.expanduser(out))
    with open(out, "w", encoding="utf-8") as f:
        f.write(cues_to_srt(translated))
    print(out)


if __name__ == "__main__":
    main()
