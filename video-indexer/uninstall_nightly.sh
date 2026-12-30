#!/bin/bash
# Remove the nightly video indexer launchd job, including jobs from earlier versions.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "$HERE/local_settings.py" remove
echo "==> Nightly indexer uninstalled."
