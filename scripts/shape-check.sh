#!/bin/sh
# Prints, read-only and redacted, what your watches' Slack tools return, so Requests from me can
# be checked against it. Run: curl -fsSL https://raw.githubusercontent.com/evanl666/chiefofstaff/preview-0174/scripts/shape-check.sh | sh
set -eu
python="$(uv tool dir)/chiefofstaff/bin/python"
[ -x "$python" ] || { echo "Chief of Staff isn't installed as a uv tool here." >&2; exit 1; }
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL https://raw.githubusercontent.com/evanl666/chiefofstaff/preview-0174/scripts/connector_shape.py -o "$tmp/connector_shape.py"
"$python" "$tmp/connector_shape.py"
