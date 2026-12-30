#!/bin/bash
# Enable this repository's privacy hooks for the current clone.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ ! -e .git ]; then
  echo "Not a Git checkout; privacy hooks were not installed." >&2
  exit 1
fi

current="$(git config --get core.hooksPath || true)"
if [ -n "$current" ] && [ "$current" != ".githooks" ]; then
  echo "Git already uses another hooksPath ($current). Leaving it unchanged." >&2
  echo "Call scripts/privacy_check.py --staged from your existing pre-commit hook." >&2
  exit 1
fi

if [ -z "$current" ]; then
  hookdir="$(git rev-parse --git-path hooks)"
  # Activating a separate hooks directory disables existing default hooks.
  if [ -d "$hookdir" ]; then
    for f in "$hookdir"/*; do
      if [ -f "$f" ] || [ -L "$f" ]; then
        case "$f" in *.sample) ;; *)
          echo "An existing hook was found: $f. Leaving existing hooks unchanged." >&2
          echo "Integrate scripts/privacy_check.py into your existing hooks instead." >&2
          exit 1 ;;
        esac
      fi
    done
  fi
fi

chmod +x .githooks/pre-commit .githooks/commit-msg .githooks/pre-push
git config --local core.hooksPath .githooks
echo "Privacy hooks enabled."
if ! command -v gitleaks >/dev/null 2>&1; then
  echo "Install Gitleaks before committing: brew install gitleaks" >&2
  echo "Commits will be blocked until Gitleaks is available." >&2
fi
