#!/bin/bash
# Usage: cutout.sh "/path/to/clip.MP4" [--device mps|cpu]
# Makes a 1080 copy, runs RVM to PNGs, then builds a transparent ProRes 4444 .mov next to the clip.
#
# RobustVideoMatting is an external GPL-3.0 project. This script only invokes it;
# it does not vendor RVM code or weights. Run tools/setup_rvm.sh first.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/.." && pwd)"
HELPER="$REPO_ROOT/video-indexer/local_settings.py"

DEVICE="mps"
IN=""

usage() {
  echo "Usage: cutout.sh /path/to/clip [--device mps|cpu]" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --device)
      [ $# -ge 2 ] || usage
      DEVICE="$2"
      shift 2
      ;;
    --device=*)
      DEVICE="${1#--device=}"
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
      if [ -n "$IN" ]; then
        echo "Unexpected argument: $1" >&2
        usage
      fi
      IN="$1"
      shift
      ;;
  esac
done

[ -n "$IN" ] && [ -f "$IN" ] || usage
case "$DEVICE" in
  mps|cpu) ;;
  *) echo "Invalid --device (use mps or cpu): $DEVICE" >&2; exit 1 ;;
esac

for tool in ffmpeg ffprobe; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing $tool. Install ffmpeg (e.g. brew install ffmpeg) and retry." >&2
    exit 1
  fi
done

RVM="$(python3 "$HELPER" rvm)" || exit 1
if [ ! -d "$RVM" ] || [ ! -f "$RVM/inference.py" ] || [ ! -x "$RVM/venv/bin/python" ]; then
  echo "RobustVideoMatting not found at: $RVM" >&2
  echo "Set RVM_DIR, or rvm_dir in video-indexer/config.local.json, then run:" >&2
  echo "  bash tools/setup_rvm.sh" >&2
  echo "Default location: ~/RobustVideoMatting" >&2
  exit 1
fi
if [ ! -f "$RVM/rvm_mobilenetv3.pth" ]; then
  echo "Missing weights rvm_mobilenetv3.pth in $RVM" >&2
  echo "Re-run: bash tools/setup_rvm.sh" >&2
  exit 1
fi

DIR="$(dirname "$IN")"
BASE="$(basename "${IN%.*}")"
SMALL="$DIR/${BASE}_1080.mp4"
PNGS="$DIR/${BASE}_cutout"
OUT="$DIR/${BASE}_cutout.mov"

FPS=$(ffprobe -v error -select_streams v:0 -show_entries stream=r_frame_rate -of csv=p=0 "$IN")
W=$(ffprobe -v error -select_streams v:0 -show_entries stream=width -of csv=p=0 "$IN")
H=$(ffprobe -v error -select_streams v:0 -show_entries stream=height -of csv=p=0 "$IN")
if [ "$W" -gt "$H" ]; then SCALE="1920:-2"; else SCALE="1080:-2"; fi
echo "Input: ${W}x${H} @ $FPS fps"

echo "1/3 Shrinking to 1080..."
ffmpeg -y -loglevel error -i "$IN" -vf "scale=$SCALE" -c:v libx264 -crf 16 -an "$SMALL"

echo "2/3 Cutting out with RVM (device=$DEVICE)..."
set +e
(
  cd "$RVM"
  venv/bin/python inference.py --variant mobilenetv3 --checkpoint rvm_mobilenetv3.pth --device "$DEVICE" \
    --input-source "$SMALL" --output-type png_sequence --output-composition "$PNGS" --seq-chunk 12 2>/dev/null
)
RVM_RC=$?
set -e
if [ "$RVM_RC" -ne 0 ]; then
  echo "RVM inference failed (exit $RVM_RC)." >&2
  echo "Hint: confirm setup with bash tools/setup_rvm.sh; if you are not on Apple Silicon, pass --device cpu." >&2
  echo "RVM errors were suppressed during the run (same as the proven workflow); re-run from \$RVM_DIR without redirect to see details." >&2
  rm -rf "$PNGS" "$SMALL"
  exit "$RVM_RC"
fi

echo "3/3 Building transparent .mov..."
ffmpeg -y -loglevel error -framerate "$FPS" -i "$PNGS/%04d.png" -c:v prores_ks -profile:v 4444 -pix_fmt yuva444p10le "$OUT"

rm -rf "$PNGS" "$SMALL"
echo "Done: $OUT"
echo "In DaVinci Resolve: import the .mov and place it on a video track above your background."
