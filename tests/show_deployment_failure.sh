#!/bin/bash
# Print the latest live-deployment failure archive for TOPOLOGY_ID (by mtime),
# or list archives newest first when no id is given.
# Usage: ./show_deployment_failure.sh [TOPOLOGY_ID]

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/.deployment_failures"
TOPOLOGY_ID="${1:-}"

python3 - "$ROOT" "$TOPOLOGY_ID" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
want = sys.argv[2] if len(sys.argv) > 2 else ""
if not root.is_dir():
    print("No failure archives under tests/.deployment_failures", file=sys.stderr)
    sys.exit(1)
dirs = [path for path in root.iterdir() if path.is_dir()]
if want:
    prefix = want + "_"
    dirs = [path for path in dirs if path.name.startswith(prefix)]
dirs.sort(key=lambda path: path.stat().st_mtime, reverse=True)
if not dirs:
    print("No matching failure archives", file=sys.stderr)
    sys.exit(1)
if not want:
    for path in dirs:
        print(path.name)
    sys.exit(0)
summary = dirs[0] / "summary.txt"
if not summary.is_file():
    print(f"No summary.txt in {dirs[0].name}", file=sys.stderr)
    sys.exit(1)
sys.stdout.write(summary.read_text(encoding="utf-8"))
PY
