#!/bin/bash
# Download a pinned, checksum-verified Gitleaks binary and print its path.
# Usage: bash scripts/install-gitleaks.sh [destination-directory]
set -euo pipefail
VERSION=8.30.1
if [ "$#" -ge 1 ]; then
  mkdir -p "$1"
  DEST="$(cd "$1" && pwd)"
else
  DEST="$(mktemp -d)"
fi
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) PLATFORM=darwin_arm64; SUM=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
  Darwin-x86_64) PLATFORM=darwin_x64; SUM=dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709 ;;
  Linux-arm64|Linux-aarch64) PLATFORM=linux_arm64; SUM=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
  Linux-x86_64) PLATFORM=linux_x64; SUM=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  *) echo "Unsupported platform. Install Gitleaks from https://github.com/gitleaks/gitleaks/releases" >&2; exit 1 ;;
esac

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
ARCHIVE="gitleaks_${VERSION}_${PLATFORM}.tar.gz"
curl --fail --silent --show-error --location \
  "https://github.com/gitleaks/gitleaks/releases/download/v$VERSION/$ARCHIVE" \
  --output "$TMP/$ARCHIVE"
python3 - "$TMP/$ARCHIVE" "$SUM" <<'PY'
import hashlib, sys
with open(sys.argv[1], "rb") as f:
    actual = hashlib.sha256(f.read()).hexdigest()
if actual != sys.argv[2]:
    raise SystemExit("Gitleaks checksum verification failed.")
PY
tar -xzf "$TMP/$ARCHIVE" -C "$DEST" gitleaks
chmod +x "$DEST/gitleaks"
echo "$DEST/gitleaks"
