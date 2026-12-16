#!/bin/sh
# Installs the released Chief of Staff (0.1.74 or newer) from PyPI as your uv tool, in place of the one you
# have (the 0.1.74 preview included). Run:
# curl -fsSL https://raw.githubusercontent.com/evanl666/chiefofstaff/preview-0174/scripts/install-0174.sh | sh
set -eu
command -v uv >/dev/null 2>&1 || { echo "uv isn't installed (https://docs.astral.sh/uv/)." >&2; exit 1; }
uv tool install --force "chiefofstaff[claude]>=0.1.74" --with "opentelemetry-api<1.46"
python="$(uv tool dir)/chiefofstaff/bin/python"
"$python" -c 'import importlib.metadata as m; print("Installed Chief of Staff", m.version("chiefofstaff"))'
echo "Now quit Chief of Staff and start it again: chiefofstaff"
