#!/usr/bin/env bash
# Run from any working directory, including from fish or a desktop terminal.
set -euo pipefail
root="$(dirname "$(readlink -f -- "${BASH_SOURCE[0]}")")"
if ! command -v python3 >/dev/null; then
    echo "Install your distribution's python3 package first, then rerun ./install.sh." >&2
    exit 1
fi
exec python3 -I -u "$root/installer/install.py" "$@"
