#!/bin/bash
# One-time setup for the local video indexer (Apple Silicon Mac).
# Safe to run again: it skips anything already installed.
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT_DIR="$(python3 "$HERE/local_settings.py" output)" || exit 1
VENV="$OUT_DIR/venv"
VISION_MODEL="$(python3 "$HERE/local_settings.py" vision)" || exit 1

say()  { printf '\n==> %s\n' "$*"; }
warn() { printf '    !! %s\n' "$*"; }

if [ "$(uname -s)" != "Darwin" ]; then
  warn "This setup is meant for macOS."; exit 1
fi

# --- Homebrew ---------------------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  if [ -x /opt/homebrew/bin/brew ]; then
    eval "$(/opt/homebrew/bin/brew shellenv)"
  else
    warn "Homebrew isn't installed. Install it from https://brew.sh and run this again."
    exit 1
  fi
fi

# --- ffmpeg / ffprobe -------------------------------------------------------
say "Checking ffmpeg"
if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  echo "    ffmpeg already installed."
else
  brew install ffmpeg || { warn "ffmpeg install failed."; exit 1; }
fi

# --- Ollama -----------------------------------------------------------------
say "Checking Ollama"
if command -v ollama >/dev/null 2>&1; then
  echo "    ollama already installed."
else
  echo "    Installing Ollama with Homebrew..."
  if ! brew install ollama; then
    warn "Couldn't install Ollama with Homebrew."
    warn "Download the free app from https://ollama.com/download, open it once, then run this again."
    exit 1
  fi
fi

# Make sure the Ollama server is running (needed to download the model)
STARTED_OLLAMA=0
if ! curl -s --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  echo "    Starting Ollama in the background..."
  nohup ollama serve >/tmp/ollama-setup.log 2>&1 &
  STARTED_OLLAMA=1
  for i in $(seq 1 30); do
    curl -s --max-time 2 http://localhost:11434/api/tags >/dev/null 2>&1 && break
    sleep 1
  done
fi
if ! curl -s --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  warn "Ollama isn't responding. Open the Ollama app (or run 'ollama serve'), then run this again."
  exit 1
fi

say "Downloading vision model $VISION_MODEL (first time only, a few GB)"
if ollama list 2>/dev/null | awk '{print $1}' | grep -qx "$VISION_MODEL"; then
  echo "    $VISION_MODEL already downloaded."
else
  ollama pull "$VISION_MODEL" || { warn "Model download failed. Check your internet and run this again."; exit 1; }
fi

# --- Python + mlx-whisper ---------------------------------------------------
say "Checking Python and mlx-whisper"
mkdir -p "$OUT_DIR"

PY=""
# 1) a python that already has mlx_whisper (e.g. the one you used for subtitles)
for cand in "$(command -v python3 || true)" /opt/homebrew/bin/python3 /usr/bin/python3 "$VENV/bin/python"; do
  if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c "import mlx_whisper" >/dev/null 2>&1; then
    PY="$cand"; echo "    mlx-whisper already installed for $cand"; break
  fi
done

# 2) otherwise use a dedicated venv (avoids Homebrew's "externally managed" pip error)
if [ -z "$PY" ]; then
  BASE=""
  for cand in /opt/homebrew/bin/python3 "$(command -v python3 || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
      BASE="$cand"; break
    fi
  done
  if [ -z "$BASE" ]; then
    echo "    Installing Python with Homebrew..."
    brew install python || { warn "Python install failed."; exit 1; }
    BASE=/opt/homebrew/bin/python3
  fi
  if [ ! -x "$VENV/bin/python" ]; then
    echo "    Creating a Python environment at $VENV"
    "$BASE" -m venv "$VENV" || { warn "Could not create venv."; exit 1; }
  fi
  echo "    Installing mlx-whisper, requests, and pyyaml..."
  "$VENV/bin/python" -m pip install --quiet --upgrade pip
  "$VENV/bin/python" -m pip install --quiet mlx-whisper requests pyyaml || { warn "pip install failed."; exit 1; }
  PY="$VENV/bin/python"
fi
# Ensure plan YAML support even when mlx-whisper came from an existing Python.
"$PY" -m pip install --quiet pyyaml >/dev/null 2>&1 || warn "Could not install PyYAML (YAML edit plans need it; JSON plans still work)."
"$PY" -c "import mlx_whisper" >/dev/null 2>&1 || { warn "mlx_whisper still not importable with $PY"; exit 1; }
echo "$PY" > "$OUT_DIR/python_path.txt"
echo "    Using Python: $PY"

# --- folders ----------------------------------------------------------------
say "Creating output folder"
mkdir -p "$OUT_DIR"
chmod +x "$HERE/index_videos.py" 2>/dev/null || true
echo "    $OUT_DIR"

# Enable local privacy checks without overriding existing user hooks.
REPO_ROOT="$(cd "$HERE/.." && pwd)"
if [ -f "$REPO_ROOT/scripts/install-hooks.sh" ]; then
  if ! command -v gitleaks >/dev/null 2>&1; then
    brew install gitleaks || warn "Could not install Gitleaks. Install it before committing changes."
  fi
  bash "$REPO_ROOT/scripts/install-hooks.sh" || warn "Privacy hooks were not installed; see README.md."
fi

say "Setup done."
cat <<EOF

Next, test on a few clips (replace the path with your clips folder).
Dry-run first, then a small --limit pass, then full:

  "$PY" "$HERE/index_videos.py" "/path/to/clips" --dry-run
  "$PY" "$HERE/index_videos.py" "/path/to/clips" --limit 5

Results go to: $OUT_DIR/video_index.md
(Keep that folder out of git — see the repo .gitignore.)
EOF
