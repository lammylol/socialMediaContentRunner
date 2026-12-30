#!/bin/bash
# Usage: subtitle_final.sh /path/to/final.mov [--model M] [--width 16] [--lines 1] [--ko]
#
# Subtitles for a FINISHED exported video so timing matches the final cut.
# Writes <name>.srt next to the video. Optional --ko also writes <name>.ko.srt
# via the local Ollama translate helper (timings unchanged).
#
# mlx-whisper / Whisper are installed by the user under their own licenses;
# this script only invokes the mlx_whisper binary.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/.." && pwd)"
HELPER="$REPO_ROOT/video-indexer/local_settings.py"

CLIP=""
MODEL="mlx-community/whisper-small.en-mlx"
WIDTH="16"
LINES="1"
DO_KO=0

usage() {
  echo "Usage: subtitle_final.sh /path/to/final.mov [--model M] [--width 16] [--lines 1] [--ko]" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --model)
      [ $# -ge 2 ] || usage
      MODEL="$2"
      shift 2
      ;;
    --model=*)
      MODEL="${1#--model=}"
      shift
      ;;
    --width)
      [ $# -ge 2 ] || usage
      WIDTH="$2"
      shift 2
      ;;
    --width=*)
      WIDTH="${1#--width=}"
      shift
      ;;
    --lines)
      [ $# -ge 2 ] || usage
      LINES="$2"
      shift 2
      ;;
    --lines=*)
      LINES="${1#--lines=}"
      shift
      ;;
    --ko)
      DO_KO=1
      shift
      ;;
    -h|--help)
      usage
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage
      ;;
    *)
      if [ -n "$CLIP" ]; then
        echo "Unexpected argument: $1" >&2
        usage
      fi
      CLIP="$1"
      shift
      ;;
  esac
done

[ -n "$CLIP" ] && [ -f "$CLIP" ] || usage

find_mlx_whisper() {
  local cand out_dir py_path venv_bin
  cand="$(python3 "$HELPER" whisper_bin 2>/dev/null || true)"
  if [ -n "$cand" ] && [ -x "$cand" ]; then
    printf '%s\n' "$cand"
    return 0
  fi

  out_dir="$(python3 "$HELPER" output 2>/dev/null || true)"
  if [ -n "$out_dir" ]; then
    py_path="$out_dir/python_path.txt"
    if [ -f "$py_path" ]; then
      local py
      py="$(tr -d '\r\n' < "$py_path")"
      if [ -n "$py" ] && [ -x "$py" ]; then
        venv_bin="$(dirname "$py")/mlx_whisper"
        if [ -x "$venv_bin" ]; then
          printf '%s\n' "$venv_bin"
          return 0
        fi
      fi
    fi
    if [ -x "$out_dir/venv/bin/mlx_whisper" ]; then
      printf '%s\n' "$out_dir/venv/bin/mlx_whisper"
      return 0
    fi
  fi

  if [ -x "$HOME/whisper-env/bin/mlx_whisper" ]; then
    printf '%s\n' "$HOME/whisper-env/bin/mlx_whisper"
    return 0
  fi

  if command -v mlx_whisper >/dev/null 2>&1; then
    command -v mlx_whisper
    return 0
  fi
  return 1
}

WHISPER="$(find_mlx_whisper || true)"
if [ -z "$WHISPER" ]; then
  echo "mlx_whisper not found." >&2
  echo "Install with: python3 -m venv ~/whisper-env && ~/whisper-env/bin/pip install mlx-whisper" >&2
  echo "Or set WHISPER_BIN / whisper_bin in video-indexer/config.local.json" >&2
  echo "Or run video-indexer/setup.sh so the indexer venv has mlx-whisper." >&2
  exit 1
fi

OUT_DIR="$(dirname "$CLIP")"
BASE="$(basename "${CLIP%.*}")"
SRT_OUT="$OUT_DIR/${BASE}.srt"

echo "Transcribing with mlx_whisper → $SRT_OUT"
"$WHISPER" "$CLIP" \
  --model "$MODEL" \
  --output-format srt \
  --output-dir "$OUT_DIR" \
  --word-timestamps True \
  --max-line-width "$WIDTH" \
  --max-line-count "$LINES"

if [ ! -f "$SRT_OUT" ]; then
  # Some mlx_whisper builds name the file from the stem; search once.
  alt="$(ls -1 "$OUT_DIR"/"$BASE"*.srt 2>/dev/null | head -n 1 || true)"
  if [ -n "$alt" ] && [ -f "$alt" ]; then
    if [ "$alt" != "$SRT_OUT" ]; then
      mv "$alt" "$SRT_OUT"
    fi
  else
    echo "Expected SRT was not written: $SRT_OUT" >&2
    exit 1
  fi
fi

echo "Done: $SRT_OUT"

if [ "$DO_KO" -eq 1 ]; then
  KO_OUT="$OUT_DIR/${BASE}.ko.srt"
  echo "Translating to Korean via local Ollama → $KO_OUT"
  python3 "$HERE/translate_srt.py" "$SRT_OUT" --lang ko --out "$KO_OUT"
  echo "Done: $KO_OUT"
fi

echo "In DaVinci Resolve: File → Import → Subtitle, then drag onto a subtitle track."
