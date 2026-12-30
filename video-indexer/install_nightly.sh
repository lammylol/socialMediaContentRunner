#!/bin/bash
# Install (or re-install) the nightly video indexer launchd job.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HELPER="$HERE/local_settings.py"
setting() { python3 "$HELPER" "$1"; }

usage() {
  cat <<'EOF'
Usage: bash install_nightly.sh [clips-folder] [options]

The clips folder may be omitted if video_dir is set in config.local.json.

Options:
  --limit N          Clips per nightly batch (default 50)
  --hour H           Hour to run, 0-23 (default 2 = 2:00 AM)
  --mirror-dir DIR   Share-folder mirror for video_index.md/jsonl + status.txt
                     (otherwise read at runtime from config.local.json)
  --no-mirror        Do not mirror after each run

Copy config.example.json to config.local.json to save your own settings.
Installing replaces any previous nightly job for this indexer.
EOF
}

warn() { printf '!! %s\n' "$*" >&2; }
say()  { printf '==> %s\n' "$*"; }

LIMIT=""
HOUR=""
VIDEO_DIR_ARG=""
MIRROR_CLI=""
MIRROR_SET=0
NO_MIRROR=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --limit) [ $# -ge 2 ] || { usage >&2; exit 2; }; LIMIT="$2"; shift 2 ;;
    --hour) [ $# -ge 2 ] || { usage >&2; exit 2; }; HOUR="$2"; shift 2 ;;
    --mirror-dir) [ $# -ge 2 ] || { usage >&2; exit 2; }; MIRROR_CLI="$2"; MIRROR_SET=1; shift 2 ;;
    --no-mirror) NO_MIRROR=1; shift ;;
    --*) warn "Unknown option: $1"; usage >&2; exit 2 ;;
    *)
      if [ -n "$VIDEO_DIR_ARG" ]; then warn "Unexpected argument: $1"; usage >&2; exit 2; fi
      VIDEO_DIR_ARG="$1"; shift ;;
  esac
done

LABEL="$(setting label)"
OUT_DIR="$(setting output)"
[ -n "$LIMIT" ] || LIMIT="$(setting limit)"
[ -n "$HOUR" ] || HOUR="$(setting hour)"
VIDEO_DIR_IN="$VIDEO_DIR_ARG"
[ -n "$VIDEO_DIR_IN" ] || VIDEO_DIR_IN="$(setting video)"

if [ -z "$VIDEO_DIR_IN" ]; then
  warn "Clips folder is required. Pass it as an argument or set video_dir in config.local.json."
  usage >&2
  exit 2
fi
VIDEO_DIR="$(cd "$VIDEO_DIR_IN" 2>/dev/null && pwd)" || {
  warn "Clips folder not found (is the drive mounted?): $VIDEO_DIR_IN"
  warn "Drag the folder from Finder into Terminal to paste its path, then retry."
  exit 1
}

case "$LIMIT" in ''|*[!0-9]*) warn "--limit must be a positive integer"; exit 1 ;; esac
case "$HOUR" in ''|*[!0-9]*) warn "--hour must be an integer 0-23"; exit 1 ;; esac
if [ "$LIMIT" -lt 1 ]; then warn "--limit must be >= 1"; exit 1; fi
if [ "$HOUR" -lt 0 ] || [ "$HOUR" -gt 23 ]; then warn "--hour must be 0-23"; exit 1; fi

# Explicit CLI mirroring is stored in the job. Otherwise the indexer reads the
# current local configuration at runtime.
_INDEXER_MIRROR_MODE=""
_INDEXER_MIRROR_DIR=""
if [ "$NO_MIRROR" -eq 1 ]; then
  _INDEXER_MIRROR_MODE="off"
elif [ "$MIRROR_SET" -eq 1 ] && [ -n "$MIRROR_CLI" ]; then
  _INDEXER_MIRROR_MODE="set"
  _INDEXER_MIRROR_DIR="$(python3 -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$MIRROR_CLI")"
fi
export _INDEXER_MIRROR_MODE _INDEXER_MIRROR_DIR

mkdir -p "$OUT_DIR"
PY=""
if [ -f "$OUT_DIR/python_path.txt" ]; then
  PY="$(sed 's/[[:space:]]*$//' "$OUT_DIR/python_path.txt")"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  if [ -x "$OUT_DIR/venv/bin/python" ]; then
    PY="$OUT_DIR/venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    PY="$(command -v python3)"
  else
    warn "No Python found. Run bash setup.sh first."
    exit 1
  fi
fi
SCRIPT="$HERE/index_videos.py"
PLIST_SRC="$HERE/videoindexer.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"
[ -f "$SCRIPT" ] || { warn "Missing $SCRIPT"; exit 1; }
[ -f "$PLIST_SRC" ] || { warn "Missing $PLIST_SRC"; exit 1; }

say "Using Python: $PY"
say "Script:       $SCRIPT"
say "Clips:        $VIDEO_DIR"
say "Batch limit:  $LIMIT"
say "Hour:         $HOUR:00"
say "Output:       $OUT_DIR"

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
python3 "$HELPER" render "$PLIST_SRC" "$TMP" "$PY" "$SCRIPT" "$VIDEO_DIR" "$LIMIT" "$OUT_DIR" "$HOUR"

mkdir -p "$HOME/Library/LaunchAgents"
python3 "$HELPER" remove
cp "$TMP" "$PLIST_DST"
chmod 600 "$PLIST_DST"
say "Wrote $PLIST_DST"
uid="$(id -u)"
launchctl bootstrap "gui/$uid" "$PLIST_DST"
say "Loaded $LABEL"

printf '\nNightly job installed (batch of %s at %s:00).\n\n' "$LIMIT" "$HOUR"
printf 'Test now:\n  launchctl kickstart -k gui/$(id -u)/%s\n\n' "$LABEL"
printf 'Check status:\n  "%s" "%s" --status\n\n' "$PY" "$SCRIPT"
printf 'One-off mirror sync:\n  "%s" "%s" --sync-only\n\n' "$PY" "$SCRIPT"
printf 'Uninstall:\n  bash "%s"\n' "$HERE/uninstall_nightly.sh"
