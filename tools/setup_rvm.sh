#!/bin/bash
# Clone RobustVideoMatting (GPL-3.0) into RVM_DIR, create its venv, install
# deps, and download official weights. Nothing is vendored into this repo.
#
# Usage: bash tools/setup_rvm.sh
# Override install location: RVM_DIR=~/path/to/RobustVideoMatting bash tools/setup_rvm.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/.." && pwd)"
HELPER="$REPO_ROOT/video-indexer/local_settings.py"

RVM_URL="https://github.com/PeterL1n/RobustVideoMatting.git"
WEIGHT_URL="https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3.pth"
WEIGHT_NAME="rvm_mobilenetv3.pth"

say()  { printf '\n==> %s\n' "$*"; }
warn() { printf '    !! %s\n' "$*" >&2; }

RVM="$(python3 "$HELPER" rvm)" || exit 1

say "RobustVideoMatting install directory: $RVM"
say "This downloads third-party GPL-3.0 code and weights outside this repository."
say "You accept RobustVideoMatting's license by installing and using it."

if [ ! -d "$RVM/.git" ]; then
  if [ -e "$RVM" ] && [ -n "$(ls -A "$RVM" 2>/dev/null || true)" ]; then
    warn "$RVM exists but is not a git clone of RobustVideoMatting."
    warn "Move it aside, or set RVM_DIR / rvm_dir to an empty path."
    exit 1
  fi
  mkdir -p "$(dirname "$RVM")"
  say "Cloning $RVM_URL"
  git clone --depth 1 "$RVM_URL" "$RVM"
else
  echo "    Already cloned at $RVM"
fi

cd "$RVM"

if [ ! -x "venv/bin/python" ]; then
  say "Creating venv"
  python3 -m venv venv
fi

say "Installing Python dependencies (torch, etc.)"
venv/bin/python -m pip install --upgrade pip
# Prefer a current torch that supports Apple MPS when available; fall back to
# the upstream pin file so non-Mac installs still work.
if [ "$(uname -s)" = "Darwin" ]; then
  venv/bin/python -m pip install torch torchvision tqdm pims av || {
    warn "Modern torch install failed; trying requirements_inference.txt pins."
    venv/bin/python -m pip install -r requirements_inference.txt
  }
else
  if [ -f requirements_inference.txt ]; then
    venv/bin/python -m pip install -r requirements_inference.txt || \
      venv/bin/python -m pip install torch torchvision tqdm pims av
  else
    venv/bin/python -m pip install torch torchvision tqdm pims av
  fi
fi

if [ ! -f "$WEIGHT_NAME" ]; then
  say "Downloading official weights: $WEIGHT_NAME"
  if command -v curl >/dev/null 2>&1; then
    curl -L --fail -o "$WEIGHT_NAME" "$WEIGHT_URL"
  else
    wget -O "$WEIGHT_NAME" "$WEIGHT_URL"
  fi
else
  echo "    $WEIGHT_NAME already present"
fi

if [ ! -f inference.py ]; then
  warn "inference.py missing in $RVM — clone looks incomplete."
  exit 1
fi

say "Done. Point cutout.sh at this install with:"
echo "    export RVM_DIR=\"$RVM\""
echo "    # or set \"rvm_dir\" in video-indexer/config.local.json"
echo "Then: bash tools/cutout.sh /path/to/clip.MP4"
