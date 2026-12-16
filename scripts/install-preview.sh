#!/bin/sh
# Installs the Chief of Staff 0.1.74 preview (branch preview-0174) as your uv tool, in place of
# the one you have. Run: curl -fsSL https://raw.githubusercontent.com/evanl666/chiefofstaff/preview-0174/scripts/install-preview.sh | sh
set -eu
command -v uv >/dev/null 2>&1 || { echo "uv isn't installed (https://docs.astral.sh/uv/)." >&2; exit 1; }
echo "Using $(uv --version)"
uv tool install --force "chiefofstaff[claude] @ git+https://github.com/evanl666/chiefofstaff@preview-0174" --with "opentelemetry-api<1.46"
python="$(uv tool dir)/chiefofstaff/bin/python"
"$python" -c 'import importlib.metadata as m; print("Installed Chief of Staff", m.version("chiefofstaff"))'
echo "Now quit Chief of Staff and start it again: chiefofstaff"
